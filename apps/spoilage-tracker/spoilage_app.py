#!/usr/bin/env python3
"""Spoilage Tracker (GUI) — expiration-date status list.

Built on the barcode-inventory scanner app's UI: a standard wireless barcode
scanner in HID / keyboard-wedge mode types a UPC/EAN burst ending with Enter,
detected by keystroke timing anywhere in the window.  Type or paste a code in
the entry box and press Enter too.

Unlike the scanner app (which creates new products), this app uses the
scanner app's labeled product databases as a read-only *reference catalogue*.
Scanning/entering a code matches a product already in that reference; when it
matches, the app works in one of two modes:

    • Delivery check-in — expiration date + shelf stock + backstock entered
      together; the dialog shows the product's current stock and adds entered
      shelf/backstock units automatically.
    • Inventory check — choose shelf vs backstock, enter total units counted,
      then add expiration-date/unit lots until the total is assigned; a final
      "Confirm this is all the stock" dialog confirms the count before that
      location's stored lots are replaced and Barcode Inventory stock is
      updated to match (absolute parity between both inventories).

Each saved entry goes into a separate spoilage SQLite store (spoilage.db) and
appears in the expiration status list (Expired / Today red / Tomorrow orange /
In 2 days yellow / later), sortable by any heading, searchable, editable
(double-click) and exportable to CSV/JSON.  "Expiring report…" prints the
coming 7-day report with red-flag notices for large quantities expiring in
3-4 days — the future daily-email body.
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
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk
import tkinter.font as tkfont

from spoilage_db import (APP_NAME, EXPORT_FIELDS, NOTE_MAX_LEN, REPORT_DAYS,
                         TRASH_RETENTION_DAYS,
                         ReferenceCatalog, SpoilageStore, build_entries,
                         combine_notes, csv_safe, daily_report_text,
                         expiring_entries, export_rows,
                         filter_entries, group_entries, is_valid_gtin,
                         is_thrown_away_group, trash_entries,
                         normalize_code, normalize_location, normalize_note,
                         parse_date_input, parse_quantity, parse_split_quantity,
                         red_flag_items, short_date_items, is_short_dated,
                         SHORT_DATE_WARNING, SHORT_DATE_TASK_TITLE)
from spoilage_mail import (DEFAULT_MAIL_CONFIG, DEFAULT_DAILY_TIME,
                           DEFAULT_FREQUENCY, REPORT_FREQUENCY_OPTIONS,
                           daily_email_due, frequency_label, load_mail_config,
                           normalize_frequency, parse_daily_time,
                           save_mail_recipients, save_mail_settings,
                           schedule_due, send_report_email)
import workflow_client
import inventory_link
import workflow_ui
from spoilage_sync import (SyncError, cloud_configured, cloud_sync_now,
                         create_short_date_task_cloud, build_short_date_task_payload,
                         fetch_report_settings_cloud, load_sync_config,
                         mark_report_sent_cloud, resolve_cloud,
                         save_report_settings_cloud, sync_now)
from inventory_parity import sync_catalog_stock


# ── modern-minimal Graphite + Teal style constants (shared with barcode-inventory) ────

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

    style.configure(".", background=MAC["bg"], foreground=MAC["text"],
                    font=MAC["font"] + (12,))
    style.configure("TFrame", background=MAC["bg"])
    style.configure("TLabel", background=MAC["bg"], foreground=MAC["text"],
                    font=MAC["font"] + (12,))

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

    style.configure("TEntry", font=MAC["font"] + (13,), fieldbackground=MAC["card"],
                    borderwidth=1, relief="solid", padding=(8, 4))
    style.map("TEntry", fieldbackground=[("focus", "#FFFFFF")])

    style.configure("TCombobox", font=MAC["font"] + (12,), fieldbackground=MAC["card"],
                    borderwidth=1, relief="solid", padding=(6, 3),
                    arrowcolor=MAC["secondary"])
    style.map("TCombobox", fieldbackground=[("focus", "#FFFFFF")])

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

    style.configure("TScrollbar", background=MAC["separator"],
                    troughcolor=MAC["bg"], borderwidth=0, arrowcolor=MAC["secondary"])
    style.map("TScrollbar", background=[("active", MAC["tertiary"])])

    style.configure("TLabelframe", background=MAC["bg"], borderwidth=0)
    style.configure("TLabelframe.Label", font=MAC["font"] + (12, "bold"),
                    background=MAC["bg"], foreground=MAC["text"])
    style.configure("TSeparator", background=MAC["separator"])


_FONT_FAMILY: dict[str, str] = {}


def font_family(kind: str) -> str:
    """First installed family from MAC[kind] ('font' or 'mono')."""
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

SORT_KEYS = {
    "status": lambda r: (int(r.get("days_until") or 0),
                         r.get("expiration_date") or ""),
    "expires": lambda r: r.get("expiration_date") or "",
    "upc": lambda r: (r.get("upc") or "").lower(),
    "title": lambda r: (r.get("title") or "").lower(),
    "brand": lambda r: (r.get("brand") or "").lower(),
    "category": lambda r: (r.get("category") or "").lower(),
    "stock": lambda r: int(r.get("remaining_quantity", r.get("quantity") or 0)),
    "shelfback": lambda r: (
        int(r.get("shelf_remaining", r.get("quantity") or 0)),
        int(r.get("backstock_remaining", 0))),
    "location": lambda r: (r.get("location") or "").lower(),
    "note": lambda r: (r.get("note") or "").lower(),
    "source": lambda r: (r.get("source_db") or "").lower(),
    "logged": lambda r: r.get("recorded_at") or "",
}


def sort_rows(rows, column, descending=False):
    """Return rows sorted by a table column (case-insensitive, stable)."""
    key = SORT_KEYS.get(column)
    if key is None:
        return list(rows)
    try:
        return sorted(rows, key=key, reverse=descending)
    except Exception:
        return list(rows)


def _format_logged(ts: str) -> str:
    """Short local timestamp for the 'Logged' table column."""
    try:
        return (datetime.fromisoformat(ts).astimezone()
                .strftime("%m-%d %H:%M"))
    except Exception:
        return (ts or "")[:16]


# ── Expiration entry dialog (the 2-question popup) ───────────────────

def confirm_short_date(parent=None) -> bool:
    """Show the red short-dated delivery warning; True = continue check-in."""
    dlg = ShortDateWarningDialog(parent)
    if parent is not None:
        try:
            dlg.transient(parent)
            dlg.grab_set()
        except Exception:
            pass
    dlg.wait_window()
    return bool(dlg.result)


class ShortDateWarningDialog(tk.Toplevel):
    """Red warning shown before saving a delivery expiring in <=8 days."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.result = False
        self.title("SHORT-DATED DELIVERY WARNING")
        self.configure(bg="#FEE2E2", highlightthickness=3, highlightbackground="#DC2626",
                       highlightcolor="#DC2626")
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        fam = font_family("font")
        outer = tk.Frame(self, bg="#FEE2E2", padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text="SHORT-DATED DELIVERY WARNING",
                 font=(fam, 16, "bold"), fg="#991B1B", bg="#FEE2E2",
                 justify="left", anchor="w").pack(anchor="w")
        tk.Label(outer, text=SHORT_DATE_WARNING, font=(fam, 12, "bold"),
                 fg="#991B1B", bg="#FEE2E2", justify="left", wraplength=500,
                 anchor="w").pack(anchor="w", pady=(10, 0))
        tk.Label(outer, text=("YOU CAN STILL CHECK IN THIS INVENTORY. AN URGENT TASK "
                              "WILL BE CREATED FOR ADMIN USERS TO CONTACT THE VENDOR "
                              "FOR CREDIT."),
                 font=(fam, 10, "bold"), fg="#7F1D1D", bg="#FEE2E2",
                 justify="left", wraplength=500, anchor="w").pack(anchor="w", pady=(8, 0))
        btns = tk.Frame(outer, bg="#FEE2E2")
        btns.pack(fill="x", pady=(14, 0))
        cont = tk.Button(btns, text="Continue check-in", command=self._continue,
                         font=(fam, 11, "bold"), bg="#B91C1C", fg="white",
                         activebackground="#991B1B", activeforeground="white",
                         relief="flat", borderwidth=0, padx=14, pady=4,
                         cursor="hand2")
        cont.pack(side="right")
        cancel = tk.Button(btns, text="Cancel", command=self._cancel,
                           font=(fam, 11), bg="#FEE2E2", fg="#991B1B",
                           activebackground="#FECACA", relief="flat",
                           borderwidth=0, padx=12, pady=4, cursor="hand2")
        cancel.pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda e: self._cancel())
        self.bind("<Return>", lambda e: self._continue())
        self.after(20, cont.focus_set)

    def _continue(self):
        self.result = True
        self.destroy()

    def _cancel(self):
        self.result = False
        self.destroy()


class ExpiryDialog(tk.Toplevel):
    """Modal delivery/expiration popup: date + shelf/backstock (or edit lot).

    Used for a new delivery entry (after a scanned/typed UPC matches a product)
    and for editing one existing entry.  New deliveries show two fields —
    **Shelf stock** and **Backstock** — entered together; editing an existing
    lot keeps its single quantity + location.  Shows the product's current
    stock total (shelf/backstock split) and the resulting totals.

    ``on_save(date_iso, shelf, backstock)`` for new deliveries;
    ``on_save(date_iso, quantity, location)`` when editing.  When ok is False,
    payload is an error message shown inline.
    """

    def __init__(self, parent, product: dict, on_save, entry: dict | None = None,
                 stock: dict | None = None):
        super().__init__(parent)
        self.product = product
        self.on_save = on_save
        self.entry = entry
        self.result = None
        self.stock = stock or {"total": 0, "shelf": 0, "backstock": 0}
        editing = entry is not None

        title = product.get("title") or "(no title)"
        self.title((("Edit expiration — " if editing else "Log delivery — ")
                   + title[:60]))
        self.configure(bg=MAC["card"])
        self.geometry("580x430")
        self.resizable(False, False)
        self.transient(parent)

        fam = font_family("font")
        mono = font_family("mono")
        outer = tk.Frame(self, bg=MAC["card"], padx=22, pady=18)
        outer.pack(fill="both", expand=True)

        tk.Label(outer, text="Edit expiration" if editing else "Log delivery",
                 font=(fam, 17, "bold"), fg=MAC["text"], bg=MAC["card"]).pack(anchor="w")

        bits = [title]
        for key in ("brand", "category", "size", "source"):
            if product.get(key):
                bits.append(str(product[key]))
        tk.Label(outer, text=" · ".join(bits), font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["card"], justify="left",
                 wraplength=530, anchor="w").pack(anchor="w", pady=(4, 0))
        tk.Label(outer, text=f"UPC/EAN  {product.get('upc', '')}",
                 font=(mono, 11), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w", pady=(3, 0))
        tk.Frame(outer, bg=MAC["separator"], height=1).pack(fill="x", pady=(12, 14))

        form = tk.Frame(outer, bg=MAC["card"])
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        tk.Label(form, text="Expiration date", font=(fam, 12),
                 fg=MAC["text"], bg=MAC["card"]).grid(
            row=0, column=0, sticky="w", padx=(0, 12), pady=7)
        self.date_var = tk.StringVar(
            value=entry["expiration_date"] if editing else "")
        self.date_entry = ttk.Entry(form, textvariable=self.date_var, width=22)
        self.date_entry.grid(row=0, column=1, sticky="ew", pady=7)
        tk.Label(form, text="YYYY-MM-DD  (or MM/DD/YYYY)", font=(fam, 10),
                 fg=MAC["secondary"], bg=MAC["card"]).grid(
            row=0, column=2, sticky="w", padx=(10, 0))

        if editing:
            tk.Label(form, text="Stock / inventory", font=(fam, 12),
                     fg=MAC["text"], bg=MAC["card"]).grid(
                row=1, column=0, sticky="w", padx=(0, 12), pady=7)
            self.qty_var = tk.StringVar(
                value=str(entry["quantity"]) if editing else "")
            self.qty_entry = ttk.Entry(form, textvariable=self.qty_var, width=22)
            self.qty_entry.grid(row=1, column=1, sticky="ew", pady=7)
            tk.Label(form, text="units received", font=(fam, 10),
                     fg=MAC["secondary"], bg=MAC["card"]).grid(
                row=1, column=2, sticky="w", padx=(10, 0))

            tk.Label(form, text="Location", font=(fam, 12),
                     fg=MAC["text"], bg=MAC["card"]).grid(
                row=2, column=0, sticky="w", padx=(0, 12), pady=7)
            self.location_var = tk.StringVar(
                value=(entry or {}).get("location", "backstock").capitalize())
            self.location_combo = ttk.Combobox(
                form, textvariable=self.location_var, state="readonly", width=20,
                values=["Backstock", "Shelf"])
            self.location_combo.grid(row=2, column=1, sticky="ew", pady=7)
            tk.Label(form, text="where this stock is kept (shelf / backstock)",
                     font=(fam, 10), fg=MAC["secondary"], bg=MAC["card"]).grid(
                row=2, column=2, sticky="w", padx=(10, 0))
        else:
            tk.Label(form, text="Shelf stock", font=(fam, 12),
                     fg=MAC["text"], bg=MAC["card"]).grid(
                row=1, column=0, sticky="w", padx=(0, 12), pady=7)
            self.shelf_var = tk.StringVar(value="")
            self.shelf_entry = ttk.Entry(form, textvariable=self.shelf_var, width=22)
            self.shelf_entry.grid(row=1, column=1, sticky="ew", pady=7)
            tk.Label(form, text="units going to the shelf", font=(fam, 10),
                     fg=MAC["secondary"], bg=MAC["card"]).grid(
                row=1, column=2, sticky="w", padx=(10, 0))

            tk.Label(form, text="Backstock", font=(fam, 12),
                     fg=MAC["text"], bg=MAC["card"]).grid(
                row=2, column=0, sticky="w", padx=(0, 12), pady=7)
            self.back_var = tk.StringVar(value="")
            self.back_entry = ttk.Entry(form, textvariable=self.back_var, width=22)
            self.back_entry.grid(row=2, column=1, sticky="ew", pady=7)
            tk.Label(form, text="units going to backstock", font=(fam, 10),
                     fg=MAC["secondary"], bg=MAC["card"]).grid(
                row=2, column=2, sticky="w", padx=(10, 0))

        self.stock_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.stock_var, font=(fam, 11, "bold"),
                 fg=MAC["text"], bg=MAC["card"], justify="left",
                 wraplength=530, anchor="w").pack(anchor="w", pady=(12, 0))
        if editing:
            self.qty_var.trace_add("write", lambda *a: self._update_stock_hint())
        else:
            self.shelf_var.trace_add("write", lambda *a: self._update_stock_hint())
            self.back_var.trace_add("write", lambda *a: self._update_stock_hint())
        self._update_stock_hint()

        self.err_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.err_var, font=(fam, 11),
                 fg=MAC["red"], bg=MAC["card"], justify="left",
                 wraplength=530, anchor="w").pack(anchor="w", pady=(8, 0))

        btns = tk.Frame(outer, bg=MAC["card"])
        btns.pack(fill="x", side="bottom", pady=(10, 0))
        self._mac_button(btns, "Save entry", self._submit,
                         primary=True).pack(side="right")
        self._mac_button(btns, "Cancel", self.destroy).pack(
            side="right", padx=(0, 8))

        self.bind("<Return>", self._submit)
        self.bind("<KP_Enter>", self._submit)
        self.bind("<Escape>", lambda e: self.destroy())
        self.after(20, self.date_entry.focus_set)

    def _update_stock_hint(self):
        total = int(self.stock.get("total") or 0)
        shelf = int(self.stock.get("shelf") or 0)
        back = int(self.stock.get("backstock") or 0)
        base = (f"Current stock: {total} units total "
                f"(Shelf {shelf} · Backstock {back})")
        if self.entry is not None:
            old_qty = int(self.entry.get("quantity") or 0)
            raw = (self.qty_var.get() or "").strip()
            if raw.isdigit():
                qty = int(raw)
                after = max(0, total - old_qty + qty)
                base += f"  →  after this entry: {after} units"
            else:
                base += "  →  enter units to see the new stock total"
        else:
            raw_s = (self.shelf_var.get() or "").strip()
            raw_b = (self.back_var.get() or "").strip()
            if (not raw_s or raw_s.isdigit()) and (not raw_b or raw_b.isdigit()) and (raw_s or raw_b):
                add_s = int(raw_s or 0)
                add_b = int(raw_b or 0)
                base += (f"  →  after this delivery: Shelf {shelf + add_s} · "
                         f"Backstock {back + add_b} · Total {total + add_s + add_b} units")
            else:
                base += "  →  enter shelf / backstock units to see the new stock total"
        self.stock_var.set(base)

    def _submit(self, event=None):
        try:
            date_iso = parse_date_input(self.date_var.get())
            if self.entry is None:
                shelf = parse_split_quantity(self.shelf_var.get(), "Shelf stock")
                back = parse_split_quantity(self.back_var.get(), "Backstock")
                if shelf + back <= 0:
                    raise ValueError(
                        "Enter shelf stock or backstock units (at least one must be more than 0).")
                if is_short_dated(date_iso) and not confirm_short_date(self):
                    return "break"
                ok, payload = self.on_save(date_iso, shelf, back)
            else:
                qty = parse_quantity(self.qty_var.get())
                location = normalize_location(self.location_var.get())
                ok, payload = self.on_save(date_iso, qty, location)
        except ValueError as exc:
            self.err_var.set(str(exc))
            return "break"
        if not ok:
            self.err_var.set(str(payload))
            return "break"
        self.result = payload
        self.destroy()
        return "break"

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


# ── Thrown away dialog ───────────────────────────────────────────────

class ThrowawayDialog(tk.Toplevel):
    """Modal popup asking how many units were thrown away for an entry.

    ``on_save(units) -> (ok, payload)``; units is the absolute number
    thrown away for this entry (0 clears the mark). Confirming marks the
    row as thrown/struck-through in the table.
    """

    def __init__(self, parent, product: dict, entry: dict, on_save):
        super().__init__(parent)
        self.product = product
        self.entry = entry
        self.on_save = on_save
        self.result = None
        title = product.get("title") or "(no title)"
        self.title(f"Thrown away — {title[:55]}")
        self.configure(bg=MAC["card"])
        self.geometry("540x340")
        self.resizable(False, False)
        self.transient(parent)
        fam = font_family("font")
        mono = font_family("mono")

        outer = tk.Frame(self, bg=MAC["card"], padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text="Mark thrown away", font=(fam, 17, "bold"),
                 fg=MAC["text"], bg=MAC["card"]).pack(anchor="w")
        bits = [title]
        for key in ("brand", "category", "size"):
            if product.get(key):
                bits.append(str(product[key]))
        tk.Label(outer, text=" · ".join(bits), font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["card"], justify="left",
                 wraplength=490, anchor="w").pack(anchor="w", pady=(4, 0))
        tk.Label(outer, text=f"UPC/EAN  {product.get('upc', '')}",
                 font=(mono, 11), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w", pady=(3, 0))
        qty = int(entry.get("quantity") or 0)
        thrown = int(entry.get("thrown_away") or 0)
        remaining = max(0, qty - thrown)
        tk.Label(outer,
                 text=(f"Expires {entry.get('expiration_date', '')} · "
                       f"{qty} unit(s) total · {remaining} remaining · "
                       f"{thrown} thrown away"),
                 font=(fam, 10), fg=MAC["secondary"],
                 bg=MAC["card"]).pack(anchor="w", pady=(4, 0))
        tk.Frame(outer, bg=MAC["separator"], height=1).pack(
            fill="x", pady=(10, 10))

        tk.Label(outer, text="How many units were thrown away?",
                 font=(fam, 13, "bold"), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w")
        self.qty_var = tk.StringVar(
            value=str(thrown if thrown > 0 else qty))
        self.qty_entry = ttk.Entry(outer, textvariable=self.qty_var, width=12)
        self.qty_entry.pack(anchor="w", pady=(6, 0))
        tk.Label(outer,
                 text=(f"Enter 0–{qty}. Confirm marks this row with "
                       "strikethrough; enter 0 to clear the mark."),
                 font=(fam, 10), fg=MAC["secondary"], bg=MAC["card"],
                 justify="left", wraplength=490, anchor="w").pack(
            anchor="w", pady=(6, 0))
        self.err_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.err_var, font=(fam, 11),
                 fg=MAC["red"], bg=MAC["card"], justify="left",
                 wraplength=490, anchor="w").pack(anchor="w", pady=(10, 0))

        btns = tk.Frame(outer, bg=MAC["card"])
        btns.pack(fill="x", side="bottom", pady=(10, 0))
        ExpiryDialog._mac_button(btns, "Confirm thrown away",
                                 self._submit, primary=True).pack(side="right")
        ExpiryDialog._mac_button(btns, "Cancel", self.destroy).pack(
            side="right", padx=(0, 8))
        self.bind("<Return>", self._submit)
        self.bind("<KP_Enter>", self._submit)
        self.bind("<Escape>", lambda e: self.destroy())
        self.after(20, self.qty_entry.focus_set)

    def _submit(self, event=None):
        try:
            units = parse_quantity(self.qty_var.get())
        except ValueError as exc:
            self.err_var.set(str(exc))
            return "break"
        max_units = int(self.entry.get("quantity") or 0)
        if units > max_units:
            self.err_var.set(
                f"Thrown away units cannot exceed the entry's units "
                f"({max_units}).")
            return "break"
        ok, payload = self.on_save(units)
        if not ok:
            self.err_var.set(str(payload))
            return "break"
        self.result = payload
        self.destroy()
        return "break"


# ── Entry details dialog (merged shelf/backstock lots + shared note) ───

class EntryDetailsDialog(tk.Toplevel):
    """Modal details for one merged product/expiration listing row.

    Shows the shelf and backstock lots behind the merged row and lets writers
    edit the shared note.  Per-lot edit/throw/delete buttons close the dialog
    with ``self.action = (name, entry_id)`` so the owner can open the normal
    dialogs for that lot.
    """

    def __init__(self, parent, group: dict, product: dict | None = None,
                 on_save_note=None, can_write: bool = True,
                 can_delete: bool = True):
        super().__init__(parent)
        self.group = group
        self.product = product or {
            "upc": group.get("upc") or "",
            "title": group.get("title") or "",
            "brand": group.get("brand") or "",
            "category": group.get("category") or "",
            "size": group.get("size") or "",
            "source": group.get("source_db") or "",
        }
        self.on_save_note = on_save_note
        self.can_write = bool(can_write)
        self.can_delete = bool(can_delete)
        self.action = None
        self.note_dirty = False
        self.result = None

        title = self.product.get("title") or group.get("title") or "(unknown product)"
        self.title(f"Entry details — {title[:60]}")
        self.configure(bg=MAC["card"])
        self.geometry("720x620")
        self.minsize(620, 520)
        self.transient(parent)
        fam = font_family("font")
        mono = font_family("mono")

        outer = tk.Frame(self, bg=MAC["card"], padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text="Entry details",
                 font=(fam, 17, "bold"), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w")
        bits = [title]
        for key in ("brand", "category", "size", "source"):
            if self.product.get(key):
                bits.append(str(self.product[key]))
        tk.Label(outer, text=" · ".join(bits), font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["card"], justify="left",
                 wraplength=660, anchor="w").pack(anchor="w", pady=(4, 0))
        tk.Label(outer,
                 text=(f"UPC/EAN  {group.get('upc', '')}  ·  "
                       f"Expires {group.get('expiration_date', '')}  ·  "
                       f"{group.get('status', '')}"),
                 font=(mono, 11), fg=MAC["text"],
                 bg=MAC["card"], justify="left", anchor="w",
                 wraplength=660).pack(anchor="w", pady=(3, 0))
        shelf_rem = int(group.get("shelf_remaining") or 0)
        back_rem = int(group.get("backstock_remaining") or 0)
        total_rem = int(group.get("remaining_quantity") or 0)
        thrown = int(group.get("thrown_away") or 0)
        summary = (f"Total remaining: {total_rem} unit(s)  ·  "
                   f"Shelf {shelf_rem}  ·  Backstock {back_rem}")
        if thrown:
            summary += f"  ·  {thrown} thrown away"
        tk.Label(outer, text=summary, font=(fam, 12, "bold"),
                 fg=MAC["text"], bg=MAC["card"], justify="left",
                 anchor="w", wraplength=660).pack(anchor="w", pady=(8, 0))
        tk.Frame(outer, bg=MAC["separator"], height=1).pack(fill="x", pady=(10, 8))

        tk.Label(outer, text="Shelf / backstock lots",
                 font=(fam, 12, "bold"), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w")
        lot_wrap = tk.Frame(outer, bg=MAC["card"])
        lot_wrap.pack(fill="x", pady=(4, 0))
        lot_cols = [
            ("location", "Location", 92),
            ("id", "Entry #", 64),
            ("quantity", "Qty", 60),
            ("thrown", "Thrown", 64),
            ("remaining", "Remaining", 78),
            ("mode", "Mode", 84),
            ("logged", "Logged", 110),
        ]
        self.lots_tree = ttk.Treeview(lot_wrap, columns=[c[0] for c in lot_cols],
                                      show="headings", height=6, selectmode="browse")
        for col, label, width in lot_cols:
            self.lots_tree.heading(col, text=label)
            self.lots_tree.column(col, width=width, minwidth=width, stretch=(col == "logged"),
                                  anchor="e" if col in ("quantity", "thrown", "remaining") else "w")
        vsb = ttk.Scrollbar(lot_wrap, orient="vertical", command=self.lots_tree.yview)
        self.lots_tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.lots_tree.pack(side="left", fill="x", expand=True)
        for row in group.get("lots") or []:
            qty = int(row.get("quantity") or 0)
            thrown_row = int(row.get("thrown_away") or 0)
            remaining = max(0, int(row.get("remaining_quantity", qty - thrown_row) or 0))
            self.lots_tree.insert(
                "", "end", iid=str(row.get("id")),
                values=(str(row.get("location") or "backstock").capitalize(),
                        f"#{row.get('id')}", qty, thrown_row, remaining,
                        row.get("entry_mode") or "delivery",
                        _format_logged(row.get("recorded_at") or "")))
        kids = self.lots_tree.get_children()
        if kids:
            self.lots_tree.selection_set(kids[0])
            self.lots_tree.focus(kids[0])
        self.lots_tree.bind("<<TreeviewSelect>>", self._update_lot_buttons)

        lot_btns = tk.Frame(outer, bg=MAC["card"])
        lot_btns.pack(fill="x", pady=(6, 0))
        self.edit_lot_btn = ExpiryDialog._mac_button(
            lot_btns, "Edit selected lot…",
            lambda: self._choose_lot_action("edit"))
        self.edit_lot_btn.pack(side="left", padx=(0, 4))
        self.throw_lot_btn = ExpiryDialog._mac_button(
            lot_btns, "Throw away selected lot…",
            lambda: self._choose_lot_action("throw"))
        self.throw_lot_btn.pack(side="left", padx=(0, 4))
        self.delete_lot_btn = ExpiryDialog._mac_button(
            lot_btns, "Delete selected lot",
            lambda: self._choose_lot_action("delete"))
        self.delete_lot_btn.pack(side="left")

        tk.Frame(outer, bg=MAC["separator"], height=1).pack(fill="x", pady=(12, 8))
        tk.Label(outer, text="Note for workers / managers (action needed)",
                 font=(fam, 12, "bold"), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w")
        self.note_text = tk.Text(outer, height=4, wrap="word",
                                 font=(fam, 12), bg=MAC["card"],
                                 fg=MAC["text"], relief="solid", borderwidth=1,
                                 highlightthickness=0, padx=10, pady=8)
        self.note_text.pack(fill="x", pady=(4, 0))
        self.note_text.insert("1.0", group.get("note") or "")
        self.note_text.configure(state="normal" if (self.can_write and on_save_note) else "disabled")
        note_row = tk.Frame(outer, bg=MAC["card"])
        note_row.pack(fill="x", pady=(8, 0))
        self.note_status_var = tk.StringVar(value="")
        tk.Label(note_row, textvariable=self.note_status_var, font=(fam, 10),
                 fg=MAC["secondary"], bg=MAC["card"]).pack(side="left")
        self.save_note_btn = ExpiryDialog._mac_button(
            note_row, "Save note", self._save_note, primary=True)
        self.save_note_btn.pack(side="right")
        if not self.can_write or not on_save_note:
            self.save_note_btn.configure(state="disabled")

        bottom = tk.Frame(outer, bg=MAC["card"])
        bottom.pack(fill="x", side="bottom", pady=(10, 0))
        ExpiryDialog._mac_button(bottom, "Close", self.destroy).pack(side="right")

        self._update_lot_buttons()
        self.bind("<Escape>", lambda e: self.destroy())
        self.after(20, self.note_text.focus_set if self.can_write and on_save_note
                   else self.lots_tree.focus_set)

    def _selected_lot_id(self):
        sel = self.lots_tree.selection()
        if not sel:
            return None
        try:
            return int(sel[0])
        except ValueError:
            return None

    def _update_lot_buttons(self, _event=None):
        has_lot = self._selected_lot_id() is not None
        self.edit_lot_btn.configure(
            state="normal" if has_lot and self.can_write else "disabled")
        self.throw_lot_btn.configure(
            state="normal" if has_lot and self.can_write else "disabled")
        self.delete_lot_btn.configure(
            state="normal" if has_lot and self.can_delete else "disabled")

    def _choose_lot_action(self, action: str):
        lot_id = self._selected_lot_id()
        if lot_id is None:
            return
        self.action = (action, lot_id)
        self.destroy()

    def _save_note(self):
        if not self.on_save_note:
            return
        raw = self.note_text.get("1.0", "end-1c")
        try:
            clean = normalize_note(raw)
        except ValueError as exc:
            self.note_status_var.set(str(exc))
            return
        ok, payload = self.on_save_note(clean)
        if not ok:
            self.note_status_var.set(str(payload))
            return
        self.note_dirty = True
        self.group["note"] = payload if isinstance(payload, str) else clean
        self.note_status_var.set("Note saved ✓")
        self.result = {"note": self.group["note"]}


# ── Quick admin stock audit dialog ────────────────────────────────────

class StockAuditDialog(tk.Toplevel):
    """Admin-only quick recount for one product/expiration date.

    Unlike the Inventory check wizard (location -> total -> date lots loop),
    this updates shelf and backstock counts directly for the selected date
    lot and mirrors the result onto Barcode Inventory on save.
    """

    def __init__(self, parent, product: dict, group: dict, on_save):
        super().__init__(parent)
        self.product = product
        self.group = group
        self.on_save = on_save
        self.result = None
        title = product.get("title") or group.get("title") or "(no title)"
        self.title(f"Audit stock — {title[:55]}")
        self.configure(bg=MAC["card"])
        self.geometry("560x390")
        self.resizable(False, False)
        self.transient(parent)
        fam = font_family("font")
        mono = font_family("mono")

        outer = tk.Frame(self, bg=MAC["card"], padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text="Audit stock", font=(fam, 17, "bold"),
                 fg=MAC["text"], bg=MAC["card"]).pack(anchor="w")
        bits = [title]
        for key in ("brand", "category", "size", "source"):
            if product.get(key):
                bits.append(str(product[key]))
        tk.Label(outer, text=" · ".join(bits), font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["card"], justify="left",
                 wraplength=510, anchor="w").pack(anchor="w", pady=(4, 0))
        tk.Label(outer,
                 text=(f"UPC/EAN  {product.get('upc') or group.get('upc', '')}  ·  "
                       f"Expires {group.get('expiration_date', '')}"),
                 font=(mono, 11), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w", pady=(3, 0))
        shelf_now = int(group.get("shelf_remaining") or 0)
        back_now = int(group.get("backstock_remaining") or 0)
        tk.Label(outer,
                 text=(f"On record for this date: Shelf {shelf_now} · "
                       f"Backstock {back_now} · Total {shelf_now + back_now} unit(s)."),
                 font=(fam, 10), fg=MAC["secondary"], bg=MAC["card"],
                 justify="left", wraplength=510, anchor="w").pack(anchor="w", pady=(4, 0))
        tk.Label(outer,
                 text=("Quick recount without the wizard. Replaces this date's "
                       "shelf/backstock lots and updates Barcode Inventory stock."),
                 font=(fam, 10), fg=MAC["secondary"], bg=MAC["card"],
                 justify="left", wraplength=510, anchor="w").pack(anchor="w", pady=(2, 0))
        tk.Frame(outer, bg=MAC["separator"], height=1).pack(fill="x", pady=(10, 10))

        form = tk.Frame(outer, bg=MAC["card"])
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        tk.Label(form, text="Shelf stock count", font=(fam, 12),
                 fg=MAC["text"], bg=MAC["card"]).grid(
            row=0, column=0, sticky="w", padx=(0, 12), pady=7)
        self.shelf_var = tk.StringVar(value=str(shelf_now))
        self.shelf_entry = ttk.Entry(form, textvariable=self.shelf_var, width=12)
        self.shelf_entry.grid(row=0, column=1, sticky="w", pady=7)
        tk.Label(form, text="Backstock count", font=(fam, 12),
                 fg=MAC["text"], bg=MAC["card"]).grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=7)
        self.back_var = tk.StringVar(value=str(back_now))
        self.back_entry = ttk.Entry(form, textvariable=self.back_var, width=12)
        self.back_entry.grid(row=1, column=1, sticky="w", pady=7)

        self.result_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.result_var, font=(fam, 10),
                 fg=MAC["secondary"], bg=MAC["card"], justify="left",
                 wraplength=510, anchor="w").pack(anchor="w", pady=(8, 0))
        self.shelf_var.trace_add("write", lambda *a: self._update_result())
        self.back_var.trace_add("write", lambda *a: self._update_result())
        self._update_result()

        self.err_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.err_var, font=(fam, 11),
                 fg=MAC["red"], bg=MAC["card"], justify="left",
                 wraplength=510, anchor="w").pack(anchor="w", pady=(6, 0))

        btns = tk.Frame(outer, bg=MAC["card"])
        btns.pack(fill="x", side="bottom", pady=(10, 0))
        ExpiryDialog._mac_button(btns, "Save audit", self._submit,
                                 primary=True).pack(side="right")
        ExpiryDialog._mac_button(btns, "Cancel", self.destroy).pack(
            side="right", padx=(0, 8))
        self.bind("<Return>", self._submit)
        self.bind("<KP_Enter>", self._submit)
        self.bind("<Escape>", lambda e: self.destroy())
        self.after(20, self.shelf_entry.focus_set)

    def _update_result(self):
        s = (self.shelf_var.get() or "").strip()
        b = (self.back_var.get() or "").strip()
        if s.isdigit() and b.isdigit():
            self.result_var.set(
                f"Barcode Inventory stock will update to match: "
                f"Shelf {int(s)} · Backstock {int(b)} · Total {int(s) + int(b)} units")
        else:
            self.result_var.set("Enter whole-number counts for shelf and backstock.")

    def _submit(self, event=None):
        try:
            shelf = parse_quantity(self.shelf_var.get())
            back = parse_quantity(self.back_var.get())
        except ValueError as exc:
            self.err_var.set(str(exc))
            return "break"
        ok, payload = self.on_save(shelf, back)
        if not ok:
            self.err_var.set(str(payload))
            return "break"
        self.result = payload
        self.destroy()
        return "break"


# ── Inventory check dialog (location -> total -> lots loop) ──────────

class InventoryCheckDialog(tk.Toplevel):
    """Modal physical inventory check workflow.

    Step 1: is this shelf stock or backstock?
    Step 2: how many total units did you count?
    Step 3+: enter an expiration date + unit count; if that count is below
    the total from step 2 the dialog refreshes for another date + count
    until all counted units are assigned.  Step 4 shows "Confirm this is all
    the stock" with the counted lots and the resulting Barcode Inventory
    stock; only confirming calls ``on_complete(location, lots) -> (ok,
    payload)``, which replaces the stored lots for that product/location and
    updates Barcode Inventory stock.  Cancellation saves nothing.
    """

    def __init__(self, parent, product: dict, on_complete,
                 stock: dict | None = None, prefill: dict | None = None):
        super().__init__(parent)
        self.product = product
        self.on_complete = on_complete
        self.stock = stock or {"total": 0, "shelf": 0, "backstock": 0}
        self.prefill = None
        if isinstance(prefill, dict):
            try:
                self.prefill = {
                    "shelf": max(0, int(prefill.get("shelf") or 0)),
                    "backstock": max(0, int(prefill.get("backstock") or 0)),
                    "total": max(0, int(prefill.get("total") or 0)),
                }
            except (TypeError, ValueError):
                self.prefill = None
        self.result = None
        self.location = ""
        self.total = 0
        self.lots: list[dict] = []
        self.assigned = 0
        self.step = "location"

        title = product.get("title") or "(no title)"
        self.title(f"Inventory check — {title[:60]}")
        self.configure(bg=MAC["card"])
        self.geometry("600x560")
        self.resizable(False, False)
        self.transient(parent)
        fam = font_family("font")
        mono = font_family("mono")

        outer = tk.Frame(self, bg=MAC["card"], padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text="Inventory check", font=(fam, 17, "bold"),
                 fg=MAC["text"], bg=MAC["card"]).pack(anchor="w")
        bits = [title]
        for key in ("brand", "category", "size", "source"):
            if product.get(key):
                bits.append(str(product[key]))
        tk.Label(outer, text=" · ".join(bits), font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["card"], justify="left",
                 wraplength=550, anchor="w").pack(anchor="w", pady=(4, 0))
        tk.Label(outer, text=f"UPC/EAN  {product.get('upc', '')}",
                 font=(mono, 11), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w", pady=(3, 0))
        st = self.stock
        tk.Label(outer,
                 text=(f"Stock on record: {st.get('total', 0)} units "
                       f"(Shelf {st.get('shelf', 0)} · "
                       f"Backstock {st.get('backstock', 0)})"),
                 font=(fam, 10), fg=MAC["secondary"],
                 bg=MAC["card"]).pack(anchor="w", pady=(4, 0))
        if self.prefill:
            self.prefill_label = tk.Label(
                outer,
                text=(f"Barcode Inventory audit override set stock to "
                      f"Shelf {self.prefill.get('shelf', 0)} · "
                      f"Backstock {self.prefill.get('backstock', 0)} · "
                      f"Total {self.prefill.get('total', 0)} units. "
                      "Verify expiration dates for this total "
                      "(the chosen location's total is prefilled)."),
                font=(fam, 10), fg=MAC["text"], bg=MAC["bg"],
                justify="left", wraplength=550, anchor="w",
                padx=8, pady=5)
            self.prefill_label.pack(anchor="w", pady=(6, 0))
        tk.Frame(outer, bg=MAC["separator"], height=1).pack(
            fill="x", pady=(10, 10))

        self.body = tk.Frame(outer, bg=MAC["card"])
        self.body.pack(fill="both", expand=True)

        # Step 1 — location
        self.loc_frame = tk.Frame(self.body, bg=MAC["card"])
        tk.Label(self.loc_frame, text="Is this shelf stock or backstock?",
                 font=(fam, 14, "bold"), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w", pady=(4, 10))
        loc_btns = tk.Frame(self.loc_frame, bg=MAC["card"])
        loc_btns.pack(anchor="w", pady=(0, 6))
        ExpiryDialog._mac_button(
            loc_btns, "Shelf stock",
            lambda: self._choose_location("shelf"), primary=True).pack(
            side="left", padx=(0, 10))
        ExpiryDialog._mac_button(
            loc_btns, "Backstock",
            lambda: self._choose_location("backstock"), primary=True).pack(
            side="left")
        tk.Label(self.loc_frame,
                 text="Shelf = out on the sales floor · Backstock = storage/back room.",
                 font=(fam, 10), fg=MAC["secondary"],
                 bg=MAC["card"]).pack(anchor="w", pady=(8, 0))

        # Step 2 — total units counted
        self.total_frame = tk.Frame(self.body, bg=MAC["card"])
        self.total_heading = tk.Label(
            self.total_frame, text="How many total units did you count?",
            font=(fam, 14, "bold"), fg=MAC["text"], bg=MAC["card"])
        self.total_heading.pack(anchor="w", pady=(4, 10))
        total_row = tk.Frame(self.total_frame, bg=MAC["card"])
        total_row.pack(anchor="w")
        self.total_var = tk.StringVar(value="")
        self.total_entry = ttk.Entry(total_row, textvariable=self.total_var,
                                     width=12)
        self.total_entry.pack(side="left")
        tk.Label(total_row, text="total units", font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["card"]).pack(
            side="left", padx=(8, 0))
        tk.Label(self.total_frame,
                 text="Enter the full physical count for this location "
                      "(0 clears the location's stored lots).",
                 font=(fam, 10), fg=MAC["secondary"], bg=MAC["card"],
                 justify="left", wraplength=540).pack(anchor="w", pady=(8, 8))
        total_btns = tk.Frame(self.total_frame, bg=MAC["card"])
        total_btns.pack(anchor="w")
        ExpiryDialog._mac_button(total_btns, "Continue",
                                 self._submit_total, primary=True).pack(
            side="left", padx=(0, 8))
        ExpiryDialog._mac_button(total_btns, "Back",
                                 self._back_to_location).pack(side="left")

        # Step 3+ — expiration date + unit count lots
        self.lots_frame = tk.Frame(self.body, bg=MAC["card"])
        self.lots_heading = tk.Label(
            self.lots_frame, text="Expiration date + unit count",
            font=(fam, 14, "bold"), fg=MAC["text"], bg=MAC["card"])
        self.lots_heading.pack(anchor="w", pady=(0, 6))
        self.progress_var = tk.StringVar(value="")
        tk.Label(self.lots_frame, textvariable=self.progress_var,
                 font=(fam, 11, "bold"), fg=MAC["text"], bg=MAC["card"],
                 justify="left", wraplength=550).pack(anchor="w", pady=(0, 8))
        lot_form = tk.Frame(self.lots_frame, bg=MAC["card"])
        lot_form.pack(anchor="w")
        tk.Label(lot_form, text="Date", font=(fam, 11),
                 fg=MAC["text"], bg=MAC["card"]).grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        self.date_var = tk.StringVar(value="")
        self.date_entry = ttk.Entry(lot_form, textvariable=self.date_var,
                                    width=16)
        self.date_entry.grid(row=0, column=1, sticky="w", pady=4)
        tk.Label(lot_form, text="YYYY-MM-DD", font=(fam, 10),
                 fg=MAC["secondary"], bg=MAC["card"]).grid(
            row=0, column=2, sticky="w", padx=(8, 16))
        tk.Label(lot_form, text="Units", font=(fam, 11),
                 fg=MAC["text"], bg=MAC["card"]).grid(
            row=0, column=3, sticky="w", padx=(0, 8), pady=4)
        self.lot_qty_var = tk.StringVar(value="")
        self.lot_qty_entry = ttk.Entry(lot_form, textvariable=self.lot_qty_var,
                                       width=10)
        self.lot_qty_entry.grid(row=0, column=4, sticky="w", pady=4)
        lot_btns = tk.Frame(self.lots_frame, bg=MAC["card"])
        lot_btns.pack(anchor="w", pady=(10, 6))
        ExpiryDialog._mac_button(lot_btns, "Add lot",
                                 self._submit_lot, primary=True).pack(
            side="left", padx=(0, 8))
        self.remove_btn = ExpiryDialog._mac_button(
            lot_btns, "Remove last", self._remove_last)
        self.remove_btn.pack(side="left")
        self.lots_var = tk.StringVar(value="No lots added yet.")
        tk.Label(self.lots_frame, textvariable=self.lots_var, font=(mono, 10),
                 fg=MAC["text"], bg=MAC["bg"], relief="flat", anchor="w",
                 justify="left", padx=10, pady=8, wraplength=520).pack(
            fill="x", anchor="w", pady=(6, 0))

        # Step 4 — final confirmation before replacing lots + updating stock
        self.confirm_frame = tk.Frame(self.body, bg=MAC["card"])
        tk.Label(self.confirm_frame, text="Confirm this is all the stock",
                 font=(fam, 14, "bold"), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w", pady=(4, 6))
        tk.Label(self.confirm_frame,
                 text="Review the counted lots and the Barcode Inventory stock "
                      "that will be updated to match.",
                 font=(fam, 10), fg=MAC["secondary"], bg=MAC["card"],
                 justify="left", wraplength=540).pack(anchor="w", pady=(0, 8))
        self.confirm_summary_var = tk.StringVar(value="")
        tk.Label(self.confirm_frame, textvariable=self.confirm_summary_var,
                 font=(mono, 10), fg=MAC["text"], bg=MAC["bg"],
                 relief="flat", anchor="w", justify="left", padx=10, pady=8,
                 wraplength=520).pack(fill="x", anchor="w", pady=(0, 8))
        confirm_btns = tk.Frame(self.confirm_frame, bg=MAC["card"])
        confirm_btns.pack(anchor="w")
        self.confirm_btn = ExpiryDialog._mac_button(
            confirm_btns, "Confirm — this is all the stock",
            self._finish, primary=True)
        self.confirm_btn.pack(side="left", padx=(0, 8))
        ExpiryDialog._mac_button(
            confirm_btns, "Back", self._back_from_confirm).pack(side="left")

        self.err_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.err_var, font=(fam, 11),
                 fg=MAC["red"], bg=MAC["card"], justify="left",
                 wraplength=550, anchor="w").pack(anchor="w", pady=(8, 0))

        btns = tk.Frame(outer, bg=MAC["card"])
        btns.pack(fill="x", side="bottom", pady=(8, 0))
        ExpiryDialog._mac_button(btns, "Cancel check",
                                 self.destroy).pack(side="right")

        self.bind("<Return>", self._on_return)
        self.bind("<KP_Enter>", self._on_return)
        self.bind("<Escape>", lambda e: self.destroy())
        self._show_step("location")

    def _planned_stock(self) -> dict:
        old = self.stock or {"total": 0, "shelf": 0, "backstock": 0}
        counted = int(self.assigned or 0)
        shelf = counted if self.location == "shelf" else int(old.get("shelf") or 0)
        back = counted if self.location == "backstock" else int(old.get("backstock") or 0)
        return {"shelf": shelf, "backstock": back, "total": shelf + back}

    def _confirm_summary_text(self) -> str:
        loc = "Shelf stock" if self.location == "shelf" else "Backstock"
        old = self.stock or {"total": 0, "shelf": 0, "backstock": 0}
        nxt = self._planned_stock()
        if self.lots:
            lot_lines = "\n".join(
                f"{i + 1}. {lot['expiration_date']} — {lot['quantity']} units"
                for i, lot in enumerate(self.lots))
            lots_block = "Lots:\n" + lot_lines
        else:
            lots_block = "No lots — 0 units counted for this location (clears its stored lots)."
        title = self.product.get("title") or self.product.get("upc") or "(no title)"
        return (
            f"Product: {title}\n"
            f"UPC/EAN: {self.product.get('upc', '')}\n"
            f"Location: {loc}\n"
            f"Counted: {self.assigned} unit(s) across {len(self.lots)} lot(s)\n"
            f"{lots_block}\n"
            f"Stock on record: {old.get('total', 0)} units "
            f"(Shelf {old.get('shelf', 0)} · Backstock {old.get('backstock', 0)})\n"
            f"Barcode Inventory stock will update to match: "
            f"Shelf {nxt['shelf']} · Backstock {nxt['backstock']} · Total {nxt['total']} units"
        )

    def _back_from_confirm(self):
        self.err_var.set("")
        self._show_step("lots" if self.total > 0 else "total")

    def _show_step(self, step: str) -> None:
        self.step = step
        for frame in (self.loc_frame, self.total_frame, self.lots_frame,
                      self.confirm_frame):
            frame.pack_forget()
        if step == "location":
            self.loc_frame.pack(fill="both", expand=True)
        elif step == "total":
            self.total_heading.configure(
                text=(f"How many total units did you count? "
                      f"({self.location.capitalize()})"))
            self.total_frame.pack(fill="both", expand=True)
            self.after(20, self.total_entry.focus_set)
        elif step == "confirm":
            self.confirm_summary_var.set(self._confirm_summary_text())
            self.confirm_frame.pack(fill="both", expand=True)
            self.after(20, self.confirm_btn.focus_set)
        else:
            self.lots_heading.configure(
                text=f"Expiration date + unit count ({self.location.capitalize()})")
            self.lots_frame.pack(fill="both", expand=True)
            self.after(20, self.date_entry.focus_set)

    def _choose_location(self, location: str) -> None:
        self.location = location
        self.err_var.set("")
        if self.prefill:
            self.total_var.set(str(self.prefill.get(location, 0)))
        else:
            self.total_var.set("")
        self._show_step("total")

    def _back_to_location(self) -> None:
        self.err_var.set("")
        self._show_step("location")

    def _submit_total(self, event=None):
        try:
            raw = (self.total_var.get() or "").strip()
            if not raw.isdigit():
                raise ValueError("Total units must be a whole number (0 or more).")
            total = int(raw)
        except ValueError as exc:
            self.err_var.set(str(exc))
            return "break"
        self.err_var.set("")
        self.total = total
        self.lots = []
        self.assigned = 0
        if total == 0:
            self._show_step("confirm")
            return "break"
        self.lot_qty_var.set("")
        self.date_var.set("")
        self._update_lots()
        self._show_step("lots")
        return "break"

    def _submit_lot(self, event=None):
        if self.step != "lots":
            return self._on_return(event)
        try:
            date_iso = parse_date_input(self.date_var.get())
            qty_raw = (self.lot_qty_var.get() or "").strip()
            if not qty_raw.isdigit():
                raise ValueError("Unit count must be a whole number (1 or more).")
            qty = int(qty_raw)
            if qty <= 0:
                raise ValueError("Unit count must be at least 1.")
        except ValueError as exc:
            self.err_var.set(str(exc))
            return "break"
        remaining = self.total - self.assigned
        if qty > remaining:
            self.err_var.set(
                f"Only {remaining} unit(s) remain to assign to dates.")
            return "break"
        self.lots.append({"expiration_date": date_iso, "quantity": qty})
        self.assigned += qty
        self.err_var.set("")
        if self.assigned >= self.total:
            self.date_var.set("")
            self.lot_qty_var.set("")
            self._update_lots()
            self._show_step("confirm")
            return "break"
        self.date_var.set("")
        self.lot_qty_var.set("")
        self._update_lots()
        self.after(10, self.date_entry.focus_set)
        return "break"

    def _remove_last(self):
        if not self.lots:
            return
        popped = self.lots.pop()
        self.assigned = max(0, self.assigned - int(popped.get("quantity") or 0))
        self.err_var.set("")
        self._update_lots()

    def _update_lots(self):
        remaining = max(0, self.total - self.assigned)
        self.progress_var.set(
            f"{self.assigned} of {self.total} units assigned · "
            f"{remaining} remaining — add a date and unit count"
            if remaining else f"{self.assigned} of {self.total} units assigned")
        if self.lots:
            lines = [f"{i + 1}. {lot['expiration_date']} — {lot['quantity']} units"
                     for i, lot in enumerate(self.lots)]
            self.lots_var.set("Lots added:\n" + "\n".join(lines))
        else:
            self.lots_var.set("No lots added yet.")
        try:
            self.remove_btn.configure(
                state="normal" if self.lots else "disabled")
        except Exception:
            pass

    def _finish(self):
        ok, payload = self.on_complete(self.location, list(self.lots))
        if not ok:
            self.err_var.set(str(payload))
            return
        self.result = payload
        self.destroy()

    def _on_return(self, event=None):
        if self.step == "total":
            return self._submit_total(event)
        if self.step == "lots":
            return self._submit_lot(event)
        if self.step == "confirm":
            return self._finish()
        return "break"


# ── Desktop email recipients dialog (running spoilage-mail.json list) ──

class RecipientsDialog(tk.Toplevel):
    """Edit the desktop SMTP report recipient list + schedule."""

    def __init__(self, parent, emails: list[str], on_save,
                 daily_time: str = DEFAULT_DAILY_TIME,
                 frequency: str = DEFAULT_FREQUENCY):
        super().__init__(parent)
        self.on_save = on_save
        self.result = None
        self.title("Report email recipients & schedule")
        self.configure(bg=MAC["card"])
        self.geometry("620x560")
        self.resizable(False, False)
        self.transient(parent)
        fam = font_family("font")
        mono = font_family("mono")

        outer = tk.Frame(self, bg=MAC["card"], padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text="Report email recipients & schedule",
                 font=(fam, 17, "bold"), fg=MAC["text"],
                 bg=MAC["card"]).pack(anchor="w")
        tk.Label(outer,
                 text=("Running list for the coming-week spoilage report "
                       "(saved in spoilage-mail.json). Every address on this "
                       "list receives both scheduled emails and manual Send "
                       "email messages. One address per line or separated by "
                       "commas. When cloud sync is connected, this schedule is "
                       "saved to the cloud Worker so daily emails keep sending "
                       "even when the desktop app is closed."),
                 font=(fam, 10), fg=MAC["secondary"], bg=MAC["card"],
                 justify="left", wraplength=560, anchor="w").pack(
            anchor="w", pady=(4, 10))
        self.text = tk.Text(outer, height=8, wrap="word", font=(mono, 11),
                            bg=MAC["bg"], fg=MAC["text"], relief="flat",
                            padx=10, pady=8)
        self.text.pack(fill="both", expand=True)
        self.text.insert("1.0", "\n".join(emails or []))
        sched = tk.Frame(outer, bg=MAC["card"])
        sched.pack(fill="x", pady=(10, 0))
        left = tk.Frame(sched, bg=MAC["card"])
        left.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(left, text="Send time (24h, store time)",
                 font=(fam, 11, "bold"), fg=MAC["text"],
                 bg=MAC["card"], anchor="w").pack(anchor="w")
        self.time_var = tk.StringVar(value=daily_time or DEFAULT_DAILY_TIME)
        self.time_entry = tk.Entry(left, textvariable=self.time_var,
                                   font=(mono, 12), bg=MAC["bg"], fg=MAC["text"],
                                   relief="flat", width=10)
        self.time_entry.pack(anchor="w", pady=(4, 0), ipady=5)
        right = tk.Frame(sched, bg=MAC["card"])
        right.pack(side="left", fill="x", expand=True)
        tk.Label(right, text="Frequency", font=(fam, 11, "bold"),
                 fg=MAC["text"], bg=MAC["card"], anchor="w").pack(anchor="w")
        self.freq_var = tk.StringVar(value=frequency_label(frequency))
        self.freq_box = ttk.Combobox(
            right, textvariable=self.freq_var, state="readonly",
            values=[label for _key, label in REPORT_FREQUENCY_OPTIONS],
            font=(fam, 11))
        self.freq_box.pack(anchor="w", fill="x", pady=(4, 0))
        self.err_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.err_var, font=(fam, 11),
                 fg=MAC["red"], bg=MAC["card"], justify="left",
                 wraplength=560, anchor="w").pack(anchor="w", pady=(8, 0))
        btns = tk.Frame(outer, bg=MAC["card"])
        btns.pack(fill="x", pady=(10, 0))
        ExpiryDialog._mac_button(btns, "Save recipients & schedule",
                                 self._submit, primary=True).pack(side="right")
        ExpiryDialog._mac_button(btns, "Cancel", self.destroy).pack(
            side="right", padx=(0, 8))
        self.bind("<Escape>", lambda e: self.destroy())
        self.after(20, self.text.focus_set)

    def _submit(self, event=None):
        raw = self.text.get("1.0", "end").strip()
        try:
            hour, minute = parse_daily_time(self.time_var.get())
        except ValueError as exc:
            self.err_var.set(str(exc))
            return "break"
        labels = {label: key for key, label in REPORT_FREQUENCY_OPTIONS}
        frequency = labels.get(self.freq_var.get().strip(),
                               self.freq_var.get().strip())
        try:
            frequency = normalize_frequency(frequency)
        except ValueError as exc:
            self.err_var.set(str(exc))
            return "break"
        send_time = f"{hour:02d}:{minute:02d}"
        ok, payload = self.on_save(raw, send_time, frequency)
        if not ok:
            self.err_var.set(str(payload))
            return "break"
        self.result = payload
        self.destroy()
        return "break"


# ── Daily expiring report popup ──────────────────────────────────────

class ReportDialog(tk.Toplevel):
    """Read-only popup showing today's + next days' expiring items."""

    def __init__(self, parent, text: str, subtitle: str = ""):
        super().__init__(parent)
        self.title("Expiring report")
        self.configure(bg=MAC["card"])
        self.geometry("640x460")
        self.resizable(False, True)
        self.transient(parent)
        fam = font_family("font")
        mono = font_family("mono")

        tk.Label(self, text="Expiring report", font=(fam, 16, "bold"),
                 fg=MAC["text"], bg=MAC["card"]).pack(anchor="w",
                                                     padx=22, pady=(18, 2))
        tk.Label(self, text=subtitle or "Items expiring in the coming week (7 days)",
                 font=(fam, 11), fg=MAC["secondary"],
                 bg=MAC["card"]).pack(anchor="w", padx=22)

        body = tk.Frame(self, bg=MAC["card"])
        body.pack(fill="both", expand=True, padx=22, pady=(12, 8))
        scroll = ttk.Scrollbar(body, orient="vertical")
        self.text = tk.Text(body, wrap="word", font=(mono, 11),
                            bg=MAC["bg"], fg=MAC["text"], relief="flat",
                            padx=14, pady=12, height=16,
                            yscrollcommand=scroll.set)
        scroll.configure(command=self.text.yview)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.insert("1.0", text)
        self.text.configure(state="disabled")

        btns = tk.Frame(self, bg=MAC["card"])
        btns.pack(fill="x", padx=22, pady=(4, 18))
        ExpiryDialog._mac_button(btns, "Close", self.destroy,
                                 primary=True).pack(side="right")
        ExpiryDialog._mac_button(btns, "Copy text", self._copy).pack(
            side="right", padx=(0, 8))

    def _copy(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self.text.get("1.0", "end-1c"))
        except Exception:
            pass


class TrashDialog(tk.Toplevel):
    """Trash can listing deleted entries kept for 14 days, with restore."""

    def __init__(self, parent, store, catalog=None, on_restored=None,
                 can_restore=True):
        super().__init__(parent)
        self.store = store
        self.catalog = catalog
        self.on_restored = on_restored
        self.can_restore = bool(can_restore)
        self.last_message = ""
        self._by_iid: dict[str, int] = {}
        self.title("Trash can")
        self.configure(bg=MAC["bg"])
        self.transient(parent)
        self.geometry("940x400")
        self.minsize(700, 320)

        fam = font_family("font")
        wrap = tk.Frame(self, bg=MAC["bg"])
        wrap.pack(fill="both", expand=True, padx=18, pady=16)
        tk.Label(wrap, text="Trash can", font=(fam, 17, "bold"),
                 fg=MAC["text"], bg=MAC["bg"]).pack(anchor="w")
        tk.Label(
            wrap,
            text="Deleted entries stay in Trash for 14 days, then are deleted "
                 "permanently. Select one or more deleted entries "
                 "(Ctrl/Shift-click) to restore them to the inventory.",
            font=(fam, 11), fg=MAC["secondary"], bg=MAC["bg"],
            justify="left", wraplength=860,
        ).pack(anchor="w", pady=(3, 10))

        table = tk.Frame(wrap, bg=MAC["bg"])
        table.pack(fill="both", expand=True)
        cols = ("deleted", "kept", "product", "upc", "expires", "units", "source")
        self.tree = ttk.Treeview(table, columns=cols, show="headings",
                                 height=8, selectmode="extended")
        for col, title, width, stretch in (
            ("deleted", "Deleted", 140, False), ("kept", "Kept for", 88, False),
            ("product", "Product", 220, True), ("upc", "UPC", 115, False),
            ("expires", "Expires", 92, False), ("units", "Units", 80, False),
            ("source", "Source", 90, False),
        ):
            self.tree.heading(col, text=title, anchor="w")
            self.tree.column(col, width=width, minwidth=60, stretch=stretch, anchor="w")
        yscroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        self.status_var = tk.StringVar(value="")
        self.status_label = tk.Label(
            wrap, textvariable=self.status_var, font=(fam, 11),
            fg=MAC["secondary"], bg=MAC["bg"], justify="left", wraplength=860)
        self.status_label.pack(anchor="w", pady=(8, 8))

        buttons = tk.Frame(wrap, bg=MAC["bg"])
        buttons.pack(fill="x")
        self.restore_btn = ExpiryDialog._mac_button(
            buttons, "Restore selected entry", self._restore_selected, primary=True)
        self.restore_btn.configure(state="disabled")
        self.restore_btn.pack(side="left")
        ExpiryDialog._mac_button(buttons, "Close", self.destroy).pack(side="right")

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
        entries = trash_entries(self.store, self.catalog)
        if not entries:
            self.status_var.set(
                "Trash is empty. Deleted entries stay here for 14 days before they are permanently removed.")
            self.status_label.configure(fg=MAC["secondary"])
            self.restore_btn.configure(state="disabled")
            return
        for entry in entries:
            tid = int(entry.get("trash_id") or 0)
            if tid <= 0:
                continue
            iid = f"t{tid}"
            self._by_iid[iid] = tid
            when = str(entry.get("deleted_at") or "").replace("T", " ")[:19]
            days = int(entry.get("days_left") or 0)
            kept = f"{days} day(s) left" if days else "<1 day left"
            remaining = int(entry.get("remaining_quantity") or 0)
            thrown = int(entry.get("thrown_away") or 0)
            units = f"{remaining} left" + (f" (-{thrown})" if thrown > 0 else "")
            self.tree.insert("", "end", iid=iid, values=(
                when, kept, entry.get("title") or "(unknown product)",
                str(entry.get("upc") or ""), str(entry.get("expiration_date") or ""),
                units, str(entry.get("source_db") or "")))
        if self.can_restore:
            self.status_var.set(
                f"{len(entries)} deleted entr{'y' if len(entries) == 1 else 'ies'} in Trash. "
                "Select one or more and press Restore selected entry.")
        else:
            self.status_var.set(
                f"{len(entries)} deleted entr{'y' if len(entries) == 1 else 'ies'} in Trash. "
                "Admin or manager permission is required to restore entries.")
        self.status_label.configure(fg=MAC["secondary"])
        self.restore_btn.configure(state="disabled")

    def _selected_ids(self) -> list[int]:
        return [self._by_iid[iid] for iid in self.tree.selection() if iid in self._by_iid]

    def _on_select(self, _event=None) -> None:
        state = "normal" if (self.can_restore and self._selected_ids()) else "disabled"
        self.restore_btn.configure(state=state)

    def _restore_selected(self) -> None:
        if not self.can_restore:
            return
        ids = self._selected_ids()
        if not ids:
            return
        restored, errors = [], []
        for tid in ids:
            entry, message = self.store.restore_trash(tid)
            if entry is not None:
                restored.append(entry)
            elif message:
                errors.append(message)
        parts = []
        if restored:
            parts.append(f"Restored {len(restored)} entr{'y' if len(restored) == 1 else 'ies'} from Trash.")
        parts.extend(errors)
        message = " ".join(parts).strip() or "Nothing was restored."
        self.last_message = message
        if restored and self.on_restored is not None:
            try:
                self.on_restored(restored)
            except Exception:
                pass
        self.refresh()
        self.status_var.set(message)
        self.status_label.configure(
            fg=MAC["green"] if restored and not errors else MAC["red"])


class UndoHistoryDialog(tk.Toplevel):
    """Query window listing the last ten edits for this desktop user."""

    def __init__(self, parent, store, on_undone=None):
        super().__init__(parent)
        self.store = store
        self.on_undone = on_undone
        self._by_iid: dict[str, int] = {}
        self.title("Undo recent changes")
        self.configure(bg=MAC["bg"])
        self.transient(parent)
        self.geometry("840x380")
        self.minsize(640, 320)

        fam = font_family("font")
        wrap = tk.Frame(self, bg=MAC["bg"])
        wrap.pack(fill="both", expand=True, padx=18, pady=16)

        tk.Label(wrap, text="Undo a recent spoilage change",
                 font=(fam, 17, "bold"), fg=MAC["text"],
                 bg=MAC["bg"]).pack(anchor="w")
        actor = store.history_actor()
        tk.Label(
            wrap,
            text=f"Showing the last 10 edits by {actor} in this store. "
                 "Select one or more changes (Ctrl/Shift-click) to undo.",
            font=(fam, 11), fg=MAC["secondary"], bg=MAC["bg"],
            justify="left", wraplength=760,
        ).pack(anchor="w", pady=(3, 10))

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
            wrap, textvariable=self.status_var, font=(fam, 11),
            fg=MAC["secondary"], bg=MAC["bg"], justify="left", wraplength=760,
        )
        self.status_label.pack(anchor="w", pady=(8, 8))

        buttons = tk.Frame(wrap, bg=MAC["bg"])
        buttons.pack(fill="x")
        self.undo_btn = ExpiryDialog._mac_button(
            buttons, "Undo selected change(s)", self._undo_selected, primary=True)
        self.undo_btn.configure(state="disabled")
        self.undo_btn.pack(side="left")
        ExpiryDialog._mac_button(buttons, "Close", self.destroy).pack(side="right")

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
        entries = self.store.recent_edits(limit=10)
        if not entries:
            self.status_var.set(
                f"No recent edits by {self.store.history_actor()} in this store."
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
        ok, message = self.store.undo_history_entries(ids)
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


# ── Main application ─────────────────────────────────────────────────

class SpoilageApp:
    """Expiration-date & incoming-stock log for existing products."""

    COLUMNS = [
        ("status", "Status", 82),
        ("expires", "Expires", 84),
        ("upc", "UPC/EAN", 104),
        ("title", "Product", 158),
        ("brand", "Brand", 78),
        ("category", "Category", 96),
        ("stock", "Stock", 68),
        ("shelfback", "Shelf / Back", 108),
        ("note", "Note", 120),
        ("source", "Source", 68),
        ("logged", "Logged", 64),
    ]

    def __init__(self, root: tk.Tk, store_path=None, reference_dir=None):
        self.root = root
        self.root.title(f"{APP_NAME} — Expiration log")
        self.root.configure(bg=MAC["bg"])
        self.root.geometry("1140x820")
        self.root.minsize(980, 660)

        self.store = SpoilageStore(store_path)
        self.catalog = ReferenceCatalog(reference_dir)

        self._buf: list[str] = []
        self._times: list[float] = []
        self._last_scan = ("", 0.0)
        self._modal_open = False
        self.scan_mode = "delivery"
        self._sort_col = "expires"
        self._sort_desc = False
        self._display_rows: list[dict] = []
        self._email_busy = False
        self._last_email_attempt = 0.0
        self._sync_busy = False
        self._shutting_down = False
        self._last_sync_attempt = 0.0
        self._last_cloud_pull_attempt = 0.0
        self._sync_fail_logged = False
        self._ui_queue: queue.Queue = queue.Queue()
        self._tick_after_id = None
        self.workflow_client = workflow_client.WorkflowClient(
            repo_dir=Path(__file__).resolve().parent)
        self.workflow_window = None
        try:
            self.workflow_client._load_state()
            self.workflow_identity = self.workflow_client.identity
        except Exception:
            self.workflow_identity = None

        self._build_ui()
        self.root.bind_all("<Key>", self._on_global_key)
        self._refresh_source_choices()
        self._apply_workflow_permissions()
        self._update_heading_indicators()
        self.refresh_list()

        labels = ", ".join(self.catalog.labels) or "none"
        self._log(f"Reference: {self.catalog.product_count} products in "
                  f"{len(self.catalog.labels)} database(s) [{labels}] — "
                  f"{self.catalog.reference_dir}")
        for err in self.catalog.errors:
            self._log(f"Reference warning: {err}")
        self._log(f"Store: {self.store.path}")
        self._log_config_state()
        self._log("Scan a UPC/EAN to log an expiration date and incoming stock.")
        try:
            self.root.after(100, self._drain_ui)
            self._tick_after_id = self.root.after(3000, self._background_tick)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Multi-user workflow identity / role permissions
    # ------------------------------------------------------------------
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

    def _workflow_write_ok(self, action: str = "") -> bool:
        if not getattr(self, "workflow_identity", None):
            return True
        if self._workflow_perm("canWriteSpoilage", True):
            return True
        who = workflow_client.display_name_from_identity(self.workflow_identity) or "Workflow user"
        self._log(f"Workflow: {who} is read-only on this account — {action or 'this action'} is disabled.")
        return False

    def _apply_workflow_permissions(self) -> None:
        ident = getattr(self, "workflow_identity", None)
        can_write = bool(not ident or self._workflow_perm("canWriteSpoilage", True))
        state_write = "normal" if can_write else "disabled"
        for attr, key in (("scan_entry", "canWriteSpoilage"), ("scan_enter_btn", "canWriteSpoilage"),
                          ("edit_btn", "canWriteSpoilage"), ("throw_btn", "canWriteSpoilage"),
                          ("undo_btn", "canWriteSpoilage"), ("delete_btn", "canDeleteSpoilage"),
                          ("email_btn", "canSendReportEmail"), ("recipients_btn", "canManageRecipients"),
                          ("sync_btn", "canSyncWrite"), ("audit_btn", "canAuditStock")):
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            try:
                widget.configure(state="normal" if (not ident or self._workflow_perm(key, True)) and (can_write or key in ("canSendReportEmail", "canManageRecipients", "canSyncWrite", "canDeleteSpoilage", "canAuditStock")) else "disabled")
            except tk.TclError:
                pass
        if hasattr(self, "mode_combo"):
            try:
                if not can_write:
                    self.mode_combo.configure(state="disabled")
                else:
                    self.mode_combo.configure(state="readonly")
            except tk.TclError:
                pass
        if ident:
            user = ident.get("user") or {}
            name = workflow_client.display_name_from_identity(ident) or workflow_client.username_from_identity(ident) or "User"
            role = workflow_client.ROLE_LABELS.get(str(user.get("role") or "readonly"), str(user.get("role") or ""))
            suffix = "" if self.workflow_client.signed_in else " · last-known identity"
            self.workflow_badge_var.set(f"Workflow: {name} ({role}){suffix}")
            self._refresh_source_choices()
        else:
            self.workflow_badge_var.set("")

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
            app_name="Spoilage Tracker")

    def _on_workflow_identity(self, identity) -> None:
        self.workflow_identity = identity
        self._apply_workflow_permissions()
        self.refresh_list()

    # ------------------------------------------------------------------
    # UI construction (mirrors the barcode-inventory scanner app)
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = self.root
        fam = font_family("font")

        # Header
        header = tk.Frame(root, bg=MAC["bg"])
        header.pack(fill="x", padx=24, pady=(16, 0))
        left = tk.Frame(header, bg=MAC["bg"])
        left.pack(side="left", anchor="w")
        tk.Label(left, text=APP_NAME, font=(fam, 22, "bold"),
                 fg=MAC["text"], bg=MAC["bg"]).pack(anchor="w")
        tk.Label(left, text="Expiration-date & incoming-stock log",
                 font=(fam, 11), fg=MAC["secondary"],
                 bg=MAC["bg"]).pack(anchor="w")
        right = tk.Frame(header, bg=MAC["bg"])
        right.pack(side="right", anchor="e")
        self.stats_var = tk.StringVar(value="")
        tk.Label(right, textvariable=self.stats_var, font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["bg"], justify="right").pack(anchor="e")
        self.red_flag_var = tk.StringVar(value="")
        tk.Label(right, textvariable=self.red_flag_var, font=(fam, 11, "bold"),
                 fg="#991B1B", bg=MAC["bg"], justify="right").pack(anchor="e")
        self.short_date_var = tk.StringVar(value="")
        self.short_date_label = tk.Label(
            right, textvariable=self.short_date_var, font=(fam, 11, "bold"),
            fg="#991B1B", bg="#FEE2E2", justify="right", padx=6, pady=3)
        self.short_date_label.pack(anchor="e", pady=(3, 0))
        self.short_date_label.pack_forget()
        self.workflow_badge_var = tk.StringVar(value="")
        tk.Label(right, textvariable=self.workflow_badge_var, font=(fam, 10),
                 fg=MAC["secondary"], bg=MAC["bg"], justify="right").pack(anchor="e")
        self.workflow_btn = self._mac_button(right, "Workflow…", self._open_workflow_ui)
        self.workflow_btn.pack(anchor="e", pady=(4, 0))

        # Toolbar: reference-database filter + actions
        toolbar = tk.Frame(root, bg=MAC["bg"])
        toolbar.pack(fill="x", padx=24, pady=(12, 8))
        tk.Label(toolbar, text="Reference database:", font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["bg"]).pack(side="left")
        self.source_var = tk.StringVar(value="All databases")
        self.source_combo = ttk.Combobox(toolbar, textvariable=self.source_var,
                                         state="readonly", width=17)
        self.source_combo.pack(side="left", padx=(8, 14))
        self.source_combo.bind("<<ComboboxSelected>>",
                               lambda e: self.refresh_list())
        self.edit_btn = self._mac_button(toolbar, "Edit entry…", self._edit_selected)
        self.edit_btn.pack(side="left", padx=(0, 4))
        self.details_btn = self._mac_button(toolbar, "Details…", self._show_details_selected)
        self.details_btn.pack(side="left", padx=(0, 4))
        self.delete_btn = self._mac_button(toolbar, "Delete", self._delete_selected)
        self.delete_btn.pack(side="left", padx=(0, 4))
        self.trash_btn = self._mac_button(toolbar, "Trash can…",
                                          self._show_trash_dialog)
        self.trash_btn.pack(side="left", padx=(0, 4))
        self._mac_button(toolbar, "Expiring report…", self._show_report).pack(
            side="left", padx=(0, 4))
        self.email_btn = self._mac_button(toolbar, "Send email",
                                          self._send_email_now)
        self.email_btn.pack(side="left", padx=(0, 4))
        self.export_btn = self._mac_button(toolbar, "Export ▾",
                                           self._show_export_menu)
        self.export_btn.pack(side="right")
        # Second action row keeps every button visible at the 980px min width.
        toolbar2 = tk.Frame(root, bg=MAC["bg"])
        toolbar2.pack(fill="x", padx=24, pady=(0, 8))
        self.recipients_btn = self._mac_button(toolbar2, "Email recipients…",
                         self._edit_recipients)
        self.recipients_btn.pack(side="left", padx=(0, 4))
        self.sync_btn = self._mac_button(toolbar2, "Sync now",
                                         self._sync_now)
        self.sync_btn.pack(side="left", padx=(0, 4))
        self._mac_button(toolbar2, "↻ Reload",
                         self._reload_reference).pack(side="left", padx=(0, 4))
        self.throw_btn = self._mac_button(toolbar2, "Thrown away…",
                         self._throw_away_selected)
        self.throw_btn.pack(side="left", padx=(0, 4))
        self.undo_btn = self._mac_button(toolbar2, "Undo changes…",
                                         self._show_undo_history)
        self.undo_btn.pack(side="left", padx=(0, 4))
        self.audit_btn = self._mac_button(toolbar2, "Audit stock…",
                                          self._audit_stock_selected)
        self.audit_btn.pack(side="left", padx=(0, 4))

        tk.Frame(root, bg=MAC["separator"], height=1).pack(
            fill="x", padx=24, pady=(2, 0))

        # Scan row
        scan_row = tk.Frame(root, bg=MAC["bg"])
        scan_row.pack(fill="x", padx=24, pady=(10, 4))
        tk.Label(scan_row, text="Mode:", font=(fam, 11),
                 fg=MAC["secondary"], bg=MAC["bg"]).pack(side="left")
        self.mode_var = tk.StringVar(value="Delivery check-in")
        self.mode_combo = ttk.Combobox(
            scan_row, textvariable=self.mode_var, state="readonly", width=18,
            values=["Delivery check-in", "Inventory check"])
        self.mode_combo.pack(side="left", padx=(6, 12))
        self.mode_combo.bind("<<ComboboxSelected>>", self._on_mode_change)
        tk.Label(scan_row, text="Scan or enter UPC/EAN:", font=(fam, 12),
                 fg=MAC["text"], bg=MAC["bg"]).pack(side="left")
        self.scan_entry = ttk.Entry(scan_row, width=22)
        self.scan_entry.pack(side="left", padx=(8, 8))
        self.scan_entry.bind("<Return>", self._manual_add)
        self.scan_entry.bind("<KP_Enter>", self._manual_add)
        self.scan_enter_btn = self._mac_button(scan_row, "Enter", self._manual_add,
                         primary=True)
        self.scan_enter_btn.pack(side="left")
        self.scan_hint_var = tk.StringVar(
            value="Delivery: date + units (adds to stock)")
        tk.Label(scan_row, textvariable=self.scan_hint_var, font=(fam, 10),
                 fg=MAC["secondary"], bg=MAC["bg"]).pack(side="left",
                                                       padx=(10, 0))

        # Search row
        search_row = tk.Frame(root, bg=MAC["bg"])
        search_row.pack(fill="x", padx=24, pady=(4, 8))
        tk.Label(search_row, text="Search:", font=(fam, 12),
                 fg=MAC["text"], bg=MAC["bg"]).pack(side="left")
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(search_row, textvariable=self.search_var,
                                      width=42)
        self.search_entry.pack(side="left", padx=(8, 0))
        self.search_var.trace_add("write", lambda *a: self.refresh_list())
        tk.Label(search_row, text="product, brand, UPC, category, source",
                 font=(fam, 10), fg=MAC["secondary"],
                 bg=MAC["bg"]).pack(side="left", padx=(10, 0))
        self.show_thrown_var = tk.BooleanVar(value=False)
        self.show_thrown_btn = ttk.Checkbutton(
            search_row, text="Show thrown away (0)", variable=self.show_thrown_var,
            command=self._on_show_thrown_toggled)
        self.show_thrown_btn.pack(side="right")

        # Expiration status table
        table_wrap = tk.Frame(root, bg=MAC["card"], highlightthickness=1,
                              highlightbackground=MAC["border"])
        table_wrap.pack(fill="both", expand=True, padx=24, pady=(0, 10))
        columns = [c[0] for c in self.COLUMNS]
        self.tree = ttk.Treeview(table_wrap, columns=columns, show="headings",
                                 selectmode="browse")
        self._col_headings: dict[str, str] = {}
        for col, title, width in self.COLUMNS:
            self._col_headings[col] = title
            self.tree.heading(col, text=title,
                              command=lambda c=col: self._sort_by(c))
            self.tree.column(
                col, width=width, minwidth=width,
                anchor="e" if col == "stock" else "w",
                stretch=(col == "title"))
        vsb = ttk.Scrollbar(table_wrap, orient="vertical",
                            command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self._edit_selected)
        self.tree.tag_configure("even", background=MAC["card"])
        self.tree.tag_configure("odd", background="#FAFAFA")
        # Color codes: expired/today red, tomorrow orange, in 2 days yellow.
        self.tree.tag_configure("expired", background="#FFD6D6",
                                foreground="#8B0000")
        self.tree.tag_configure("today", background="#FFE0E0",
                                foreground="#991B1B")
        self.tree.tag_configure("tomorrow", background="#FFEDD5",
                                foreground="#9A3412")
        self.tree.tag_configure("two_days", background="#FEF9C3",
                                foreground="#854D0E")
        self._strike_font = tkfont.Font(family=font_family("font"), size=11,
                                        overstrike=1)
        self.tree.tag_configure("thrown", font=self._strike_font)

        # Activity log
        log_wrap = tk.Frame(root, bg=MAC["bg"])
        log_wrap.pack(fill="x", padx=24, pady=(0, 14))
        log_head = tk.Frame(log_wrap, bg=MAC["bg"])
        log_head.pack(fill="x")
        tk.Label(log_head, text="Activity Log", font=(fam, 11, "bold"),
                 fg=MAC["text"], bg=MAC["bg"]).pack(side="left")
        tk.Button(log_head, text="Clear", command=self._clear_log,
                  font=(fam, 10), fg=MAC["accent"], bg=MAC["bg"],
                  activebackground=MAC["separator"], activeforeground=MAC["accent"],
                  relief="flat", borderwidth=0, cursor="hand2").pack(side="right")
        self.log_text = tk.Text(log_wrap, height=6, wrap="word",
                                font=(font_family("mono"), 10),
                                bg=MAC["card"], fg=MAC["text"],
                                relief="solid", borderwidth=1,
                                highlightthickness=0, state="disabled",
                                padx=12, pady=8)
        self.log_text.pack(fill="both", expand=True, pady=(4, 0))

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

    # ------------------------------------------------------------------
    # Logging / stats / reference choices / list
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
        s = self.store.stats(today=date.today(), days_ahead=REPORT_DAYS)
        self.stats_var.set(
            f"{s['entries']} entries · {s['units']} units · "
            f"{s['expiring']} expiring in next {REPORT_DAYS + 1} days · "
            f"{s['expired']} expired")

    def _refresh_source_choices(self) -> None:
        labels = sorted(self.catalog.labels, key=str.casefold)
        ident = getattr(self, "workflow_identity", None)
        if ident:
            allowed = [lbl for lbl in labels if workflow_client.access_for_label(ident, lbl) != "none"]
            if ident.get("aisles_restricted") or (ident.get("user") or {}).get("role") == "readonly":
                labels = allowed + [lbl for lbl in labels if lbl not in allowed and not ident.get("aisles_restricted")]
            elif allowed:
                labels = allowed
        values = ["All databases"] + labels
        self.source_combo.configure(values=values)
        if self.source_var.get() not in values:
            self.source_var.set("All databases")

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

    def _filtered_rows(self, sorted_for_display: bool = True) -> list[dict]:
        source = self.source_var.get() if hasattr(self, "source_var") else ""
        source_filter = None if source in ("", "All databases") else source
        rows = build_entries(self.store, self.catalog, today=date.today(),
                             source_db=source_filter)
        ident = getattr(self, "workflow_identity", None)
        if ident and ident.get("aisles_restricted") and source_filter is None:
            allowed_set = {lbl for lbl in self.catalog.labels
                           if workflow_client.access_for_label(ident, lbl) != "none"}
            rows = [r for r in rows if not r.get("source_db") or r.get("source_db") in allowed_set]
        query = self.search_var.get() if hasattr(self, "search_var") else ""
        rows = filter_entries(rows, query)
        rows = group_entries(rows)
        self._update_thrown_control(
            sum(1 for r in rows if is_thrown_away_group(r)))
        show_thrown = bool(getattr(self, "show_thrown_var", None)
                           and self.show_thrown_var.get())
        if show_thrown:
            rows = [r for r in rows if is_thrown_away_group(r)]
        else:
            rows = [r for r in rows if not is_thrown_away_group(r)]
        if sorted_for_display:
            rows = sort_rows(rows, self._sort_col, self._sort_desc)
        return rows

    def _update_thrown_control(self, count: int) -> None:
        label = f"Show thrown away ({max(0, int(count))})"
        btn = getattr(self, "show_thrown_btn", None)
        if btn is not None:
            try:
                btn.configure(text=label)
            except tk.TclError:
                pass

    def _on_show_thrown_toggled(self) -> None:
        self.refresh_list()

    @staticmethod
    def _shelfback_text(row: dict) -> str:
        shelf = int(row.get("shelf_remaining") or 0)
        back = int(row.get("backstock_remaining") or 0)
        return f"S {shelf} · B {back}"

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

    def refresh_list(self, prefer_id=None) -> None:
        self._update_trash_button()
        rows = self._filtered_rows()
        self._display_rows = rows
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for idx, r in enumerate(rows):
            level = r.get("level") or "ok"
            if level in ("expired", "today", "tomorrow", "two_days"):
                tags = (level,)
            else:
                tags = ("even" if idx % 2 == 0 else "odd",)
            if int(r.get("thrown_away") or 0) > 0:
                tags = tags + ("thrown",)
            stock = int(r.get("remaining_quantity", r.get("quantity", 0)) or 0)
            thrown = int(r.get("thrown_away") or 0)
            stock_text = str(stock) + (f" (-{thrown})" if thrown else "")
            note_text = " ".join(str(r.get("note") or "").split())
            self.tree.insert(
                "", "end", iid=str(r.get("key")), tags=tags,
                values=(r.get("status") or "", r.get("expiration_date") or "",
                        r.get("upc") or "",
                        r.get("title") or "(unknown product)", r.get("brand") or "",
                        r.get("category") or "", stock_text,
                        self._shelfback_text(r),
                        note_text,
                        r.get("source_db") or "",
                        _format_logged(r.get("recorded_at") or "")))
        select_key = self._key_for_prefer(rows, prefer_id)
        if select_key is not None and self.tree.exists(str(select_key)):
            self.tree.selection_set(str(select_key))
            self.tree.focus(str(select_key))
            self.tree.see(str(select_key))
        flags = red_flag_items(rows, today=date.today())
        if flags:
            top = flags[0]
            more = f" (+{len(flags) - 1} more)" if len(flags) > 1 else ""
            self.red_flag_var.set(
                f"🚩 RED FLAG: {top['title'] or top['upc']} — "
                f"{top['units']} units expiring in 3–4 days{more}")
        else:
            self.red_flag_var.set("")
        short_items = short_date_items(rows, today=date.today())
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
            self.short_date_var.set(
                f"🚩 SHORT-DATED DELIVERY: {top['title'] or top['upc']} — "
                f"{top['units']} units{(' · ' + when) if when else ''}{more} "
                "— CONTACT VENDOR FOR CREDIT")
            self.short_date_label.pack(anchor="e", pady=(3, 0))
        else:
            self.short_date_var.set("")
            self.short_date_label.pack_forget()
        self.update_stats()

    # ------------------------------------------------------------------
    # Column sorting (click heading: ascending first, again: descending)
    # ------------------------------------------------------------------
    def _sort_by(self, column: str) -> None:
        if self._sort_col == column:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = column
            self._sort_desc = False
        self._update_heading_indicators()
        selected = self._selected_id()
        self.refresh_list(prefer_id=selected)

    def _update_heading_indicators(self) -> None:
        for col, base in self._col_headings.items():
            arrow = ""
            if col == self._sort_col:
                arrow = "  ▼" if self._sort_desc else "  ▲"
            self.tree.heading(col, text=base + arrow)

    def _selected_key(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return str(sel[0])

    def _selected_group(self):
        key = self._selected_key()
        if key is None:
            return None
        for row in getattr(self, "_display_rows", []):
            if row.get("key") == key:
                return row
        return None

    def _selected_id(self):
        group = self._selected_group()
        if group is None:
            return None
        try:
            return int(group.get("id") or 0)
        except (TypeError, ValueError):
            return None

    # ------------------------------------------------------------------
    # Scanning / typing a code -> match reference -> auto expiry popup
    # ------------------------------------------------------------------
    def _already_handled(self, code: str) -> bool:
        last_code, last_t = self._last_scan
        return code == last_code and (time.monotonic() - last_t) < 0.5

    def _handle_code(self, code: str) -> None:
        self._last_scan = (code, time.monotonic())
        self.process_scan(code)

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
        if self._modal_open:
            return
        if event.widget is getattr(self, "search_entry", None):
            return
        if event.widget is getattr(self, "source_combo", None):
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
            self._buf, self._times = [], []

    def process_scan(self, code: str) -> None:
        """Match a scanned/entered code to the reference product catalogue.

        A match immediately opens the expiration popup (date + stock).  A
        code that isn't in any reference database logs a warning and logs
        nothing.
        """
        if not self._workflow_write_ok("scan entries"):
            return
        code = normalize_code(code)
        if not code:
            return
        if not code.isdigit():
            self._log(f"Ignored non-numeric input: {code!r}")
            return
        if not is_valid_gtin(code):
            self._log(f"{code}: warning — GTIN check digit failed "
                      f"(possible mis-scan); matching against reference anyway")

        # Reference DBs may have been updated by the scanner app meanwhile.
        try:
            self.catalog.reload()
            self._refresh_source_choices()
        except Exception as exc:
            self._log(f"Reference reload skipped: {exc}")

        product = self.catalog.lookup(code)
        if not product:
            self._log(f"{code}: not found in reference databases "
                      f"({self.catalog.reference_dir.name}) — no expiration logged")
            try:
                self.root.bell()
            except Exception:
                pass
            self._show_unknown_product_dialog(code)
            return

        self._log(f"{code}  {product.get('title') or '(no title)'}  "
                  f"[{product.get('source', '')}] — "
                  + ("inventory check" if self.scan_mode == "inventory"
                     else "enter date + shelf / backstock"))
        if self.scan_mode == "inventory":
            self._open_inventory_check_dialog(product)
        else:
            self._open_entry_dialog(product)

    def _show_unknown_product_dialog(self, code: str) -> None:
        can_create = self._workflow_perm("canCreateProducts", True)
        win = tk.Toplevel(self.root)
        win.title("Product not in the database")
        win.transient(self.root)
        try:
            win.grab_set()
        except Exception:
            pass
        body = ttk.Frame(win, padding=18)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=inventory_link.UNKNOWN_PRODUCT_MESSAGE,
                  wraplength=460, justify="left").pack(anchor="w")
        ttk.Label(body, text=f"UPC/EAN: {code}", style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        if not can_create:
            ttk.Label(body, text="Your account does not have permission to create new products — ask an admin.",
                      wraplength=460, justify="left").pack(anchor="w", pady=(8, 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(18, 0))

        def open_inventory():
            win.destroy()
            ok, msg = inventory_link.launch_inventory_add(code)
            self._log(msg)
            if not ok:
                messagebox.showerror("Barcode Inventory", msg, parent=self.root)

        cancel = tk.Button(row, text="Cancel", command=win.destroy)
        cancel.pack(side="right")
        open_btn = tk.Button(row, text="Open Barcode Inventory", command=open_inventory,
                             state=("normal" if can_create else "disabled"))
        open_btn.pack(side="right", padx=(0, 8))
        try:
            (open_btn if can_create else cancel).focus_set()
        except Exception:
            pass
        return win

    def _on_mode_change(self, event=None):
        val = self.mode_var.get()
        if val.startswith("Inventory"):
            self.scan_mode = "inventory"
            self.scan_hint_var.set("Inventory check: shelf/backstock → total → date lots")
            self._log("Mode: Inventory check — scan UPC, choose shelf/backstock, "
                      "enter total units, then add date + unit lots.")
        else:
            self.scan_mode = "delivery"
            self.scan_hint_var.set("Delivery: date + shelf / backstock (adds to stock)")
            self._log("Mode: Delivery check-in — scan UPC, enter expiration date "
                      "+ shelf stock + backstock; stock is added automatically.")

    # ------------------------------------------------------------------
    # Entry dialog / edit / delete
    # ------------------------------------------------------------------
    def _center_dialog(self, dlg) -> None:
        try:
            dlg.update_idletasks()
            rw, rh = self.root.winfo_width(), self.root.winfo_height()
            rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
            w = dlg.winfo_width() or dlg.winfo_reqwidth()
            h = dlg.winfo_height() or dlg.winfo_reqheight()
            x = rx + max(0, (rw - w) // 2)
            y = ry + max(0, (rh - h) // 2)
            dlg.geometry(f"+{x}+{y}")
        except Exception:
            pass

    def _create_short_date_task(self, product: dict, saved: dict):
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
            task = create_short_date_task_cloud(info, config=load_sync_config())
            if task:
                self._log(f"Urgent short-dated task created: "
                          f"{task.get('title', SHORT_DATE_TASK_TITLE)}"
                          + (f" [aisle {task.get('db_slug')}]" if task.get("db_slug") else ""))
            return task
        except Exception as exc:
            try:
                if getattr(self.workflow_client, "signed_in", False):
                    users = self.workflow_client.directory() or []
                    admins = [u for u in users
                              if str((u or {}).get("role") or "").lower() == "admin"]
                    payload = build_short_date_task_payload(info, admins)
                    resp = self.workflow_client.create_task(payload)
                    task = resp.get("task") if isinstance(resp, dict) else None
                    if task:
                        return task
            except Exception:
                pass
            self._log(f"Short-dated task warning: {exc}")
            return None

    def _open_entry_dialog(self, product: dict, entry: dict | None = None):
        """Open the delivery dialog (date + shelf/backstock) or edit dialog."""
        stock = self.store.stock_by_location(product["upc"])

        if entry is None:
            def on_save(date_iso: str, shelf: int, backstock: int):
                try:
                    recs = self.store.add_delivery_entry(
                        product["upc"], date_iso, shelf, backstock,
                        product.get("source", ""))
                except ValueError as exc:
                    return False, str(exc)
                if not recs:
                    return False, "No delivery lots were saved."
                first = recs[0]
                return True, {
                    "entries": recs, "id": first["id"], "upc": first["upc"],
                    "source_db": first.get("source_db", ""),
                    "expiration_date": first["expiration_date"],
                    "quantity": int(shelf) + int(backstock),
                    "shelf_quantity": int(shelf),
                    "backstock_quantity": int(backstock),
                    "location": f"shelf {int(shelf)} · backstock {int(backstock)}",
                }
        else:
            def on_save(date_iso: str, qty: int, location: str):
                try:
                    rec = self.store.update_entry(
                        entry["id"], date_iso, qty, location=location)
                    if rec is None:
                        return False, "This entry no longer exists."
                except ValueError as exc:
                    return False, str(exc)
                return True, rec

        self._modal_open = True
        dlg = ExpiryDialog(self.root, product, on_save, entry=entry,
                           stock=stock)
        self._center_dialog(dlg)
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.wait_window()
        self._modal_open = False
        self._buf, self._times = [], []
        saved = dlg.result
        if saved:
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
                        f"expires {saved['expiration_date']} · "
                        f"stock {saved['quantity']} · "
                        f"{saved.get('location', 'backstock')} "
                        f"[{saved.get('source_db', '')}]")
                self._log(
                    f"Current stock for {product.get('title') or product['upc']}: "
                    f"{self.store.current_stock(product['upc'])} units")
            else:
                self._log(
                    f"Updated entry #{entry['id']}: "
                    f"{product.get('upc', saved['upc'])} — "
                    f"expires {saved['expiration_date']} · "
                    f"stock {saved['quantity']} · "
                    f"{saved.get('location', 'backstock')}")
            self._sync_inventory_stock(sync_upc, sync_source, log=True)
            if entry is None and (
                any(int(e.get("short_dated") or 0) for e in (saved.get("entries") or []))
                or is_short_dated(saved.get("expiration_date") or "")
            ):
                self._create_short_date_task(product, saved)
            self.refresh_list(prefer_id=saved["id"])
            self._maybe_sync_auto()
        else:
            self._log("Expiration entry cancelled — nothing logged.")
        try:
            self.scan_entry.focus_set()
            self.root.update_idletasks()
        except Exception:
            pass

    def _sync_inventory_stock(self, upc: str, source_label: str = "",
                              log: bool = False) -> dict:
        """Mirror Spoilage stock totals onto the local Barcode Inventory DB."""
        try:
            stock = self.store.stock_by_location(upc)
            res = sync_catalog_stock(self.catalog, upc, source_label or "", stock,
                                     actor="Spoilage Tracker")
        except Exception as exc:
            res = {"updated": False, "error": str(exc)}
        if log and res.get("updated"):
            where = res.get("source_db") or ""
            self._log(
                f"Barcode Inventory stock synced"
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
            self._sync_inventory_stock(
                code, product.get("source") or "", log=log)

    def open_inventory_check_deeplink(self, upc: str, shelf=None,
                                      backstock=None, total=None) -> None:
        """Handle --inventory-check UPC from a Barcode Inventory audit link."""
        code = normalize_code(str(upc or "")) or str(upc or "").strip()
        self.catalog.reload()
        product = self.catalog.lookup(code)
        if not product:
            self._log(f"{code}: inventory check link — not found in reference databases")
            try:
                self.root.bell()
            except Exception:
                pass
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
            self.mode_var.set("Inventory check")
            self.scan_hint_var.set(
                "Inventory check: shelf/backstock → total → date lots")
        self._log(
            f"{code}  {product.get('title') or '(no title)'}  "
            f"[{product.get('source', '')}] — inventory check link")
        self._open_inventory_check_dialog(product, prefill=prefill)

    def _open_inventory_check_dialog(self, product: dict, prefill=None):
        """Inventory check workflow: location -> total -> date/unit lots -> confirm."""
        upc = product["upc"]
        stock = self.store.stock_by_location(upc)
        parity = {}

        def on_complete(location: str, lots: list[dict]):
            if not self._workflow_write_ok("inventory check"):
                return False, "Your account only has read access."
            if not self._workflow_perm("canResetStock", True):
                return False, "Your account does not have permission to reset or override stock counts."
            try:
                rows = self.store.replace_count_lots(
                    upc, location, lots, product.get("source", ""))
            except ValueError as exc:
                return False, str(exc)
            res = self._sync_inventory_stock(
                upc, product.get("source", ""), log=False)
            parity.clear()
            parity.update(res or {})
            return True, rows

        self._modal_open = True
        dlg = InventoryCheckDialog(self.root, product, on_complete,
                                   stock=stock, prefill=prefill)
        self._center_dialog(dlg)
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.wait_window()
        self._modal_open = False
        self._buf, self._times = [], []
        saved = dlg.result
        if saved is not None:
            loc = dlg.location
            rows = self.store.list_entries()
            mine = [r for r in rows if r["upc"] == upc
                    and (r.get("location") or "backstock") == loc]
            units = sum(int(r.get("quantity") or 0) for r in mine)
            self._log(
                f"Inventory check ({loc}): "
                f"{product.get('title') or upc} — stock {units} unit(s) "
                f"across {len(mine)} lot(s) "
                f"[{product.get('source', '')}]")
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
        try:
            self.scan_entry.focus_set()
            self.root.update_idletasks()
        except Exception:
            pass

    def _update_trash_button(self) -> None:
        btn = getattr(self, "trash_btn", None)
        if btn is None:
            return
        try:
            count = int(self.store.trash_count())
        except Exception:
            count = 0
        label = "Trash can…" if count <= 0 else f"Trash can ({count})…"
        try:
            if str(btn.cget("text")) != label:
                btn.configure(text=label)
        except tk.TclError:
            pass

    def _show_trash_dialog(self) -> None:
        if not self._workflow_write_ok("manage Trash") or not self._workflow_perm(
                "canDeleteSpoilage", True):
            return
        self._modal_open = True
        dlg = TrashDialog(self.root, self.store, self.catalog,
                          on_restored=self._after_trash_restored,
                          can_restore=self._workflow_perm("canDeleteSpoilage", True))
        self._center_dialog(dlg)
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.wait_window()
        self._modal_open = False
        self._buf, self._times = [], []
        restored_any = bool(dlg.last_message.startswith("Restored "))
        if dlg.last_message:
            self._log(dlg.last_message)
        self._update_trash_button()
        self.refresh_list()
        if restored_any:
            self._maybe_sync_auto()
        try:
            self.scan_entry.focus_set()
        except Exception:
            pass

    def _after_trash_restored(self, entries: list[dict]) -> None:
        upcs: set[str] = set()
        for entry in entries or []:
            upc = str(entry.get("upc") or "")
            if upc:
                upcs.add(upc)
            product = self.catalog.lookup(upc) or {}
            title = (product.get("title") or entry.get("title") or upc
                     or "(unknown product)")
            self._log(
                f"Restored from Trash: {title} · UPC {upc} · expires "
                f"{entry.get('expiration_date')} · stock {entry.get('quantity')} unit(s)")
        if upcs:
            self._sync_changed_inventory_stocks(sorted(upcs), log=False)
        self.refresh_list()

    def _show_undo_history(self) -> None:
        if not self._workflow_write_ok("undo changes"):
            return
        self._modal_open = True
        dlg = UndoHistoryDialog(self.root, self.store,
                                on_undone=self._after_undo_history)
        self._center_dialog(dlg)
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.wait_window()
        self._modal_open = False
        self._buf, self._times = [], []
        try:
            self.scan_entry.focus_set()
        except Exception:
            pass

    def _after_undo_history(self, ok: bool, message: str) -> None:
        self._log(message)
        if ok:
            upcs = sorted({str(r.get("upc") or "") for r in self.store.list_entries()
                           if r.get("upc")})
            self._sync_changed_inventory_stocks(upcs, log=False)
            self.refresh_list()
            self._maybe_sync_auto()

    def _product_for_row(self, row: dict) -> dict:
        product = self.catalog.lookup(row["upc"])
        if product:
            return product
        return {"upc": row["upc"], "title": "", "brand": "", "category": "",
                "size": "", "source": row.get("source_db") or ""}

    def _throw_away_row(self, row: dict) -> None:
        entry_id = int(row["id"])
        product = self._product_for_row(row)

        def on_save(units: int):
            try:
                rec = self.store.update_entry(entry_id, thrown_away=units)
            except ValueError as exc:
                return False, str(exc)
            if rec is None:
                return False, "This entry no longer exists."
            return True, rec

        self._modal_open = True
        dlg = ThrowawayDialog(self.root, product, row, on_save)
        self._center_dialog(dlg)
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.wait_window()
        self._modal_open = False
        self._buf, self._times = [], []
        saved = dlg.result
        if saved is not None:
            title = product.get("title") or row["upc"]
            thrown = int(saved.get("thrown_away") or 0)
            if thrown > 0:
                self._log(
                    f"Marked thrown away: entry #{entry_id} {title} — "
                    f"{thrown} of {int(saved.get('quantity') or 0)} unit(s) "
                    f"thrown away ({max(0, int(saved.get('quantity') or 0) - thrown)} remaining)")
            else:
                self._log(f"Cleared thrown-away mark for entry #{entry_id} {title}.")
            self._sync_inventory_stock(
                saved.get("upc") or row.get("upc") or "",
                product.get("source") or saved.get("source_db") or row.get("source_db") or "",
                log=True)
            self.refresh_list(prefer_id=entry_id)
            self._maybe_sync_auto()
        else:
            self._log("Thrown away cancelled — nothing changed.")
        try:
            self.scan_entry.focus_set()
            self.root.update_idletasks()
        except Exception:
            pass

    def _throw_away_selected(self):
        if not self._workflow_write_ok("throw away units"):
            return
        if not self._workflow_perm("canRemoveStock", True):
            self._log("Workflow: throw away units blocked — your account does not "
                      "have permission to remove stock.")
            return
        group = self._selected_group()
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

    def _edit_selected(self, event=None):
        if not self._workflow_write_ok("edit entries"):
            return "break"
        group = self._selected_group()
        if group is None:
            self._log("Select an expiration entry first (or double-click a row).")
            return "break"
        lots = group.get("lots") or []
        if len(lots) > 1:
            self._log("This merged entry has multiple shelf/backstock lots — "
                      "opening Details… to choose a lot.")
            self._show_details_group(group)
            return "break"
        entry_id = int(group.get("id") or 0)
        row = self.store.get_entry(entry_id)
        if not row:
            self._log(f"Entry #{entry_id} no longer exists.")
            self.refresh_list()
            return "break"
        self._open_entry_dialog(self._product_for_row(row), entry=row)
        return "break"

    def _show_details_selected(self):
        group = self._selected_group()
        if group is None:
            self._log("Select an expiration entry first to see its details.")
            return
        self._show_details_group(group)

    def _show_details_group(self, group: dict) -> None:
        """Details modal: shelf/backstock lots + shared note + per-lot actions."""
        key = str(group.get("key") or "")
        upc = str(group.get("upc") or "")
        exp = str(group.get("expiration_date") or "")
        product = self.catalog.lookup(upc) or {
            "upc": upc, "title": group.get("title") or "",
            "brand": group.get("brand") or "", "category": group.get("category") or "",
            "size": group.get("size") or "", "source": group.get("source_db") or "",
        }
        ident = getattr(self, "workflow_identity", None)
        can_write = bool(not ident or self._workflow_perm("canWriteSpoilage", True))
        can_delete = bool(not ident or self._workflow_perm("canDeleteSpoilage", True))
        title = product.get("title") or upc

        def on_save_note(note: str):
            try:
                rows = self.store.set_entry_note(upc, exp, note)
            except ValueError as exc:
                return False, str(exc)
            if not rows:
                return False, "This entry no longer exists."
            self._log(f"Note saved: {title} — expires {exp} · UPC {upc}")
            self._maybe_sync_auto()
            return True, normalize_note(note)

        self._modal_open = True
        dlg = EntryDetailsDialog(self.root, group, product=product,
                                 on_save_note=on_save_note,
                                 can_write=can_write, can_delete=can_delete)
        self._center_dialog(dlg)
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.wait_window()
        self._modal_open = False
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
                if not self._workflow_write_ok("edit entries"):
                    pass
                else:
                    self._open_entry_dialog(self._product_for_row(row), entry=row)
            elif kind == "throw":
                if self._workflow_write_ok("throw away units"):
                    self._throw_away_row(row)
            elif kind == "delete":
                if self._workflow_write_ok("delete entries") and self._workflow_perm("canDeleteSpoilage", True):
                    if self._delete_single_row(row):
                        self.refresh_list(prefer_id=key)
        elif note_dirty:
            self.refresh_list(prefer_id=key)
        try:
            self.scan_entry.focus_set()
            self.root.update_idletasks()
        except Exception:
            pass

    def _delete_single_row(self, row: dict) -> bool:
        entry_id = int(row["id"])
        prod = self.catalog.lookup(row["upc"]) or {}
        title = prod.get("title") or "(unknown product)"
        if not messagebox.askyesno(
                "Delete expiration entry",
                f"Delete this entry?\n\n{title}\n"
                f"Expires {row['expiration_date']} · stock {row['quantity']} · "
                f"{row.get('location') or 'backstock'}\n"
                f"UPC {row['upc']}",
                parent=self.root):
            return False
        if self.store.delete_entry(entry_id):
            self._log(f"Deleted entry #{entry_id}: {title} — "
                      f"expires {row['expiration_date']} · stock {row['quantity']}")
            self._sync_inventory_stock(
                row.get("upc") or "", prod.get("source") or row.get("source_db") or "",
                log=True)
            self._maybe_sync_auto()
            return True
        self.refresh_list()
        return False

    def _delete_selected(self, event=None):
        if not self._workflow_write_ok("delete entries") or not self._workflow_perm("canDeleteSpoilage", True):
            return "break"
        group = self._selected_group()
        if group is None:
            self._log("Select an expiration entry to delete.")
            return "break"
        lots = group.get("lots") or []
        if len(lots) == 1:
            row = self.store.get_entry(int(group.get("id") or 0))
            if not row:
                self.refresh_list()
                return "break"
            self._delete_single_row(row)
            return "break"
        title = group.get("title") or "(unknown product)"
        shelf = int(group.get("shelf_remaining") or 0)
        back = int(group.get("backstock_remaining") or 0)
        if not messagebox.askyesno(
                "Delete expiration entry",
                f"Delete this entry?\n\n{title}\n"
                f"Expires {group.get('expiration_date')} · stock {shelf + back} "
                f"(Shelf {shelf} · Backstock {back})\n"
                f"{len(lots)} lot(s)\nUPC {group.get('upc')}",
                parent=self.root):
            return "break"
        deleted = 0
        for lot in lots:
            if self.store.delete_entry(int(lot.get("id") or 0)):
                deleted += 1
        if deleted:
            self._log(f"Deleted entry: {title} — expires {group.get('expiration_date')} · "
                      f"{deleted} lot(s) removed (Shelf {shelf} · Backstock {back})")
            prod = self.catalog.lookup(group.get("upc")) or {}
            self._sync_inventory_stock(
                group.get("upc") or "",
                prod.get("source") or group.get("source_db") or "", log=True)
            self._maybe_sync_auto()
        self.refresh_list()
        return "break"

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
        group = self._selected_group()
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
        box = {}

        def on_save(shelf: int, back: int):
            try:
                rows = self.store.audit_stock(
                    upc, exp, shelf, back, source_db=source_label)
            except ValueError as exc:
                return False, str(exc)
            parity = self._sync_inventory_stock(upc, source_label, log=False)
            box.clear()
            box.update({"rows": rows, "shelf": shelf, "backstock": back,
                        "inventory": parity or {}})
            return True, dict(box)

        self._modal_open = True
        dlg = StockAuditDialog(self.root, product, group, on_save)
        self._center_dialog(dlg)
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.wait_window()
        self._modal_open = False
        self._buf, self._times = [], []
        saved = dlg.result
        if saved is not None:
            title = product.get("title") or upc
            shelf = int(saved.get("shelf") or 0)
            back = int(saved.get("backstock") or 0)
            self._log(
                f"Stock audit saved: {title} — expires {exp} · "
                f"Shelf {shelf} · Backstock {back} · Total {shelf + back} unit(s)")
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
        try:
            self.scan_entry.focus_set()
            self.root.update_idletasks()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Expiring report (today + the next two days, future email body)
    # ------------------------------------------------------------------
    def _show_report(self) -> None:
        today = date.today()
        entries = expiring_entries(self.store, self.catalog, today=today,
                                   days_ahead=REPORT_DAYS)
        text = daily_report_text(entries, today=today, days_ahead=REPORT_DAYS)
        subtitle = (f"{len(entries)} item(s) expiring in the coming week "
                    f"({REPORT_DAYS + 1} days) — {today.isoformat()}")
        dlg = ReportDialog(self.root, text, subtitle)
        self._center_dialog(dlg)

    def _edit_recipients(self) -> None:
        """Edit the desktop SMTP report recipient list + shared cloud schedule."""
        if not self._workflow_perm("canManageRecipients", True):
            return
        try:
            cfg = load_mail_config()
            current = list(cfg.to_addrs)
            send_time = cfg.daily_time
            frequency = getattr(cfg, "frequency", DEFAULT_FREQUENCY)
        except Exception:
            current, send_time, frequency = [], DEFAULT_DAILY_TIME, DEFAULT_FREQUENCY

        cloud_cfg = None
        cloud_on = False
        try:
            cloud_cfg = load_sync_config()
            cloud_on = cloud_configured(cloud_cfg)
        except Exception:
            cloud_on = False
        if cloud_on:
            try:
                info = fetch_report_settings_cloud(config=cloud_cfg, timeout=10)
                if isinstance(info, dict):
                    effective = info.get("effective") or info.get("recipients") or info.get("fallback") or []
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
                emails = save_mail_settings(
                    raw, daily_time=new_time, frequency=new_frequency,
                    daily_auto=True)
            except (OSError, ValueError) as exc:
                return False, f"Could not save recipients: {exc}"
            if cloud_on:
                try:
                    res = save_report_settings_cloud(
                        emails, new_time, new_frequency,
                        config=cloud_cfg, timeout=10)
                    if isinstance(res, dict) and res.get("schedule"):
                        sch = res["schedule"]
                        self._log("Cloud report schedule saved: "
                                  f"{frequency_label(sch.get('frequency'))} at "
                                  f"{sch.get('send_time')} — "
                                  f"{len(emails)} recipient(s)")
                    else:
                        self._log("Cloud report schedule saved: "
                                  f"{frequency_label(new_frequency)} at "
                                  f"{new_time} — {len(emails)} recipient(s)")
                except Exception as exc:
                    return False, (
                        "Saved locally, but cloud schedule update failed: "
                        f"{exc}")
            self._log("Report recipients saved: "
                      + (", ".join(emails) if emails else "(none)")
                      + f" · {frequency_label(new_frequency)} at {new_time}")
            return True, {"emails": emails, "send_time": new_time,
                          "frequency": new_frequency}

        self._modal_open = True
        dlg = RecipientsDialog(self.root, current, on_save,
                               daily_time=send_time, frequency=frequency)
        self._center_dialog(dlg)
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.wait_window()
        self._modal_open = False
        self._buf, self._times = [], []
        try:
            self.scan_entry.focus_set()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def _show_export_menu(self) -> None:
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Export CSV…", command=lambda: self._export("csv"))
        menu.add_command(label="Export JSON…", command=lambda: self._export("json"))
        try:
            x = self.export_btn.winfo_rootx()
            y = (self.export_btn.winfo_rooty()
                 + self.export_btn.winfo_height())
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _export(self, fmt: str) -> None:
        rows = self._filtered_rows(sorted_for_display=False)
        if not rows:
            self._log("Nothing to export — no expiration entries match.")
            return
        rows = sorted(rows, key=lambda r: (r["expiration_date"], r["id"]))
        default = f"spoilage-{date.today():%Y%m%d}.{fmt}"
        path = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=f".{fmt}",
            initialfile=default, filetypes=[(fmt.upper(), f"*.{fmt}")],
            title=f"Export spoilage entries as {fmt.upper()}")
        if not path:
            return
        out_rows = export_rows(rows)
        try:
            if fmt == "json":
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(out_rows, fh, indent=2, ensure_ascii=False)
            else:
                with open(path, "w", newline="", encoding="utf-8") as fh:
                    writer = csv.DictWriter(fh, fieldnames=list(EXPORT_FIELDS))
                    writer.writeheader()
                    writer.writerows({k: csv_safe(v) for k, v in row.items()}
                                     for row in out_rows)
        except OSError as exc:
            self._log(f"Export failed: {exc}")
            return
        self._log(f"Exported {len(rows)} entries to {path}")

    # ------------------------------------------------------------------
    # Email reports + cloud sync (button-triggered, scheduled, automatic)
    # ------------------------------------------------------------------
    def _log_config_state(self) -> None:
        try:
            mcfg = load_mail_config()
            if mcfg.configured:
                freq = frequency_label(getattr(mcfg, "frequency", "daily"))
                self._log(f"Daily email: on — {freq} at {mcfg.daily_time} → "
                          f"{', '.join(mcfg.to_addrs)} "
                          "(cloud scheduler when connected, else local auto-check + button)")
            else:
                self._log("Daily email: off — create spoilage-mail.json "
                          "(see spoilage-mail.example.json)")
        except Exception as exc:
            self._log(f"Daily email config error: {exc}")
        try:
            scfg = load_sync_config()
            cloud_on = cloud_configured(scfg)
            github_on = scfg.configured and scfg.enabled and not scfg.problems()
            if cloud_on:
                web_url, _token, _actor, _device = resolve_cloud(scfg)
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

    def _ui(self, fn) -> None:
        """Queue a callable to run on the Tk main thread."""
        self._ui_queue.put(fn)

    def _drain_ui(self) -> None:
        if self._shutting_down:
            return
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass
        try:
            self.root.after(100, self._drain_ui)
        except Exception:
            pass

    def _schedule_background_tick(self) -> None:
        if self._shutting_down:
            return
        try:
            self._tick_after_id = self.root.after(15000,
                                                  self._background_tick)
        except Exception:
            pass

    def _background_tick(self) -> None:
        """Periodic check: scheduled daily email + pending cloud sync."""
        if self._shutting_down:
            return
        self._check_scheduled_email()
        self._maybe_sync_auto()
        self._schedule_background_tick()

    # -- email ---------------------------------------------------------
    def _start_email_worker(self, trigger: str = "manual") -> None:
        try:
            cfg = load_mail_config()
        except Exception as exc:
            self._log(f"Email failed ({trigger}): {exc}")
            return
        problems = cfg.problems()
        if problems:
            self._log("Email not configured: " + "; ".join(problems)
                      + " — create spoilage-mail.json "
                        "(see spoilage-mail.example.json).")
            return
        if self._email_busy:
            if trigger == "manual":
                self._log("Email is already being sent…")
            return
        self._email_busy = True
        self._last_email_attempt = time.monotonic()
        today = date.today()
        entries = expiring_entries(self.store, self.catalog, today=today,
                                   days_ahead=REPORT_DAYS)

        def work():
            send_cfg = cfg
            cloud_cfg = None
            cloud_on = False
            try:
                cloud_cfg = load_sync_config()
                cloud_on = cloud_configured(cloud_cfg)
            except Exception:
                cloud_on = False
            if cloud_on:
                try:
                    info = fetch_report_settings_cloud(config=cloud_cfg, timeout=10)
                    if isinstance(info, dict):
                        effective = info.get("effective") or info.get("recipients") or []
                        if effective:
                            send_cfg = replace(cfg, to_addrs=list(effective))
                except Exception as exc:
                    msg = f"Cloud recipient list unavailable, using local mail config: {exc}"
                    self._ui(lambda m=msg: self._log(m))
            try:
                res = send_report_email(send_cfg, entries, today=today,
                                        days_ahead=REPORT_DAYS)
                now_local = datetime.now()
                self.store.set_meta("last_daily_email_date", today.isoformat())
                self.store.set_meta("last_daily_email_at",
                                    now_local.isoformat(timespec="seconds"))
                if cloud_on:
                    try:
                        mark_report_sent_cloud(config=cloud_cfg, timeout=8)
                    except Exception:
                        pass
                msg = (f"Email sent ({trigger}): {res['subject']} → "
                       f"{res['sent_to']}")
                self._ui(lambda: self._log(msg))
            except Exception as exc:
                msg = f"Email failed ({trigger}): {exc}"
                self._ui(lambda: self._log(msg))
            finally:
                self._email_busy = False

        threading.Thread(target=work, daemon=True,
                         name="spoilage-email").start()

    def _send_email_now(self) -> None:
        if not self._workflow_perm("canSendReportEmail", True):
            return
        self._start_email_worker(trigger="manual")

    def _check_scheduled_email(self) -> None:
        if self._email_busy:
            return
        try:
            cloud_cfg = load_sync_config()
            if cloud_configured(cloud_cfg):
                # The Worker cron scheduler owns daily emails when cloud sync
                # is connected, so the desktop app never sends duplicates.
                return
        except Exception:
            pass
        try:
            cfg = load_mail_config()
        except Exception:
            return
        if not cfg.configured or not getattr(cfg, "daily_auto", True):
            return
        now = datetime.now()
        last = (self.store.get_meta("last_daily_email_at", "") or
                self.store.get_meta("last_daily_email_date", "") or "")
        try:
            due = schedule_due(now, cfg.daily_time,
                               getattr(cfg, "frequency", DEFAULT_FREQUENCY),
                               last)
        except ValueError:
            return
        if due:
            # Back off scheduled retries after a failure (manual send is
            # unaffected): don't hammer the server every tick.
            if time.monotonic() - self._last_email_attempt < 300.0:
                return
            freq = frequency_label(getattr(cfg, "frequency", "daily"))
            self._log(f"Scheduled email due ({freq} at {cfg.daily_time}) — "
                      "sending report…")
            self._start_email_worker(trigger="scheduled")

    # -- cloud sync (D1 push/pull + GitHub backup) -----------------------
    def _maybe_sync_auto(self) -> None:
        if self._sync_busy or self._shutting_down:
            return
        try:
            cfg = load_sync_config()
        except Exception:
            return
        cloud_on = cloud_configured(cfg)
        github_on = cfg.configured and cfg.enabled and not cfg.problems()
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

    @staticmethod
    def _sync_summary(trigger: str, cloud_res: dict | None) -> str:
        if not cloud_res:
            return ""
        applied = cloud_res.get("applied") or {}
        bits = []
        for key, label in (("created", "created"), ("updated", "updated"),
                           ("deleted", "deleted"), ("conflicts", "conflict(s)")):
            n = int(applied.get(key) or 0)
            if n:
                bits.append(f"{key} {n}" if key == "conflicts" else f"{label} {n}")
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

    def _start_sync_worker(self, trigger: str = "manual", cfg=None) -> None:
        cfg = cfg or load_sync_config()
        cloud_on = cloud_configured(cfg)
        github_problems = cfg.problems()
        github_on = bool(cfg.configured and cfg.enabled and not github_problems)
        if not cloud_on and not github_on:
            if trigger == "manual":
                self._log("Cloud sync not configured: "
                          + ("; ".join(github_problems) if github_problems else
                             "disabled in spoilage-sync.json"))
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
            cloud_res = None
            github_res = None
            cloud_err = github_err = None
            if cloud_on:
                try:
                    cloud_res = cloud_sync_now(config=cfg, store=store,
                                               catalog=catalog)
                except Exception as exc:
                    cloud_err = exc
            cloud_changed = bool(
                cloud_res and (cloud_res.get("changed_local") or
                               any((cloud_res.get("applied") or {}).get(k)
                                   for k in ("created", "updated", "deleted")) or
                               cloud_res.get("deleted_sent")))
            if cloud_res and cloud_res.get("changed_local"):
                changed_upcs = cloud_res.get("changed_upcs") or []
                if changed_upcs:
                    self._sync_changed_inventory_stocks(changed_upcs, log=False)
            should_backup = github_on and (
                trigger == "manual" or was_dirty or cloud_changed)
            if should_backup:
                try:
                    github_res = sync_now(config=cfg, store=store,
                                          catalog=catalog)
                except Exception as exc:
                    github_err = exc
            if cloud_on and not github_on and not cloud_err:
                # No GitHub backup configured: clear dirty once cloud push
                # succeeded and no local write happened during the request.
                if str(store.get_meta("revision", "0") or "0") == rev_before:
                    store.set_meta("dirty", "0")
            if cloud_err:
                should_log = (not self._sync_fail_logged or trigger == "manual")
                if should_log:
                    self._sync_fail_logged = True
                    msg = f"Cloud sync ({trigger}) unavailable: {cloud_err}"
                    if trigger in ("auto", "pull"):
                        msg += " — will retry automatically when online."
                    self._ui(lambda: self._log(msg))
                if github_res is not None:
                    self._ui(lambda: self._log(
                        f"Backup sync ({trigger}): uploaded {len(github_res['files'])} "
                        f"files to {github_res['repo']} at {github_res['uploaded_at']}"))
                if github_err and (not self._sync_fail_logged or trigger == "manual"):
                    self._sync_fail_logged = True
                    self._ui(lambda: self._log(
                        f"Backup sync ({trigger}) unavailable: {github_err}"))
            elif github_err:
                should_log = (not self._sync_fail_logged or trigger == "manual")
                if cloud_res is not None:
                    msg = self._sync_summary(trigger, cloud_res)
                    if trigger == "manual" or cloud_changed or was_dirty:
                        self._ui(lambda: self._log(msg))
                    if cloud_res.get("changed_local"):
                        self._ui(lambda: self.refresh_list())
                if should_log:
                    self._sync_fail_logged = True
                    self._ui(lambda: self._log(
                        f"Backup sync ({trigger}) unavailable: {github_err} "
                        "— D1 sync still succeeded; will retry automatically."))
            else:
                self._sync_fail_logged = False
                if cloud_res is not None:
                    msg = self._sync_summary(trigger, cloud_res)
                    quiet = (trigger == "pull" and not cloud_changed
                             and not cloud_res.get("conflicts")
                             and not cloud_res.get("errors"))
                    if trigger == "manual" or not quiet:
                        self._ui(lambda: self._log(msg))
                    conflicts = cloud_res.get("conflicts") or []
                    if conflicts:
                        fields = sorted({str(c.get("label") or c.get("field"))
                                         for c in conflicts})
                        detail = ("Cloud sync kept cloud value(s) for conflicting "
                                  "field(s): " + ", ".join(fields))
                        self._ui(lambda: self._log(detail))
                    if cloud_res.get("changed_local"):
                        self._ui(lambda: self.refresh_list())
                if github_res is not None:
                    msg = (f"Backup sync ({trigger}): uploaded "
                           f"{len(github_res['files'])} files to {github_res['repo']} "
                           f"({github_res['report_count']} expiring items) "
                           f"at {github_res['uploaded_at']}")
                    self._ui(lambda: self._log(msg))
            self._sync_busy = False

        threading.Thread(target=work, daemon=True,
                         name="spoilage-sync").start()

    def _sync_now(self) -> None:
        if not self._workflow_perm("canSyncWrite", True):
            return
        self._start_sync_worker(trigger="manual")

    def shutdown(self) -> None:
        """Stop timers and attempt a final cloud sync before exiting."""
        if self._shutting_down:
            return
        self._shutting_down = True
        try:
            if self._tick_after_id is not None:
                self.root.after_cancel(self._tick_after_id)
        except Exception:
            pass
        try:
            cfg = load_sync_config()
            cloud_on = cloud_configured(cfg)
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
                            result["cloud"] = cloud_sync_now(
                                config=cfg, store=self.store,
                                catalog=self.catalog)
                        if github_on and (dirty or cloud_needs):
                            result["github"] = sync_now(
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


def _requested_legacy_tk(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ.get("GROCERY_UI", "").strip().lower()
    legacy = env in ("tk", "tkinter") or "--legacy-tk" in argv
    if "--legacy-tk" in argv:
        argv = [arg for arg in argv if arg != "--legacy-tk"]
    return legacy, argv


def main_tk(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Spoilage Tracker GUI — expiration-date log for existing "
                    "products from the barcode-inventory databases.")
    parser.add_argument("--store", help="spoilage SQLite file "
                        "(default: spoilage.db next to the scripts)")
    parser.add_argument("--reference-dir", help="folder with the scanner app's "
                        "product databases (default: sibling "
                        "barcode-inventory/databases, else ./reference)")
    parser.add_argument("--inventory-check", metavar="UPC",
                        help="open Inventory check for this UPC on startup "
                             "(used by the Barcode Inventory audit override link)")
    parser.add_argument("--shelf", type=int, default=None,
                        help="prefill Shelf total for --inventory-check")
    parser.add_argument("--backstock", type=int, default=None,
                        help="prefill Backstock total for --inventory-check")
    parser.add_argument("--total", type=int, default=None,
                        help="overall stock total from the Barcode Inventory audit")
    args = parser.parse_args(argv)

    root = tk.Tk()
    setup_mac_style(ttk.Style())
    app = SpoilageApp(root, store_path=args.store,
                      reference_dir=args.reference_dir)
    if args.inventory_check:
        root.after(200, lambda: app.open_inventory_check_deeplink(
            args.inventory_check, shelf=args.shelf,
            backstock=args.backstock, total=args.total))

    def on_close():
        app.shutdown()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()
    return 0


def main(argv=None) -> int:
    """Launch the PySide6 UI by default; Tk stays via --legacy-tk/GROCERY_UI=tk."""
    legacy, argv = _requested_legacy_tk(argv)
    if not legacy:
        try:
            from spoilage_qt.app import main as qt_main
        except ImportError as exc:
            print(f"PySide6 UI unavailable ({exc}); falling back to the legacy Tk UI.",
                  file=sys.stderr)
        else:
            return int(qt_main(argv) or 0)
    return main_tk(argv)


if __name__ == "__main__":
    raise SystemExit(main())
