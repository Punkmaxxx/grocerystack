"""Tk UI for barcode-inventory data-quality reports + enrichment previews.

The report is read-only for duplicates/GS1; guided actions require explicit
user actions (open product, choose keeper, preview enrichment before applying,
move aisle, or explicit confirmed duplicate removal). Nothing is auto-deleted
or auto-overwritten.
"""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

import data_quality as dq
from inventory_db import move_product_to_database


def _labels_for(app) -> dict[str, str]:
    labels: dict[str, str] = {}
    try:
        for lbl in sorted(app.registry.list_labels(), key=str.casefold):
            labels[app_db_slug(lbl)] = lbl
    except Exception:
        pass
    labels.setdefault(app_db_slug(app.label), app.label)
    return labels


def app_db_slug(label: str) -> str:
    from inventory_db import slugify
    return slugify(label)


class DataQualityDialog(tk.Toplevel):
    """Notebook report: Duplicates / Missing fields / GS1 / guided actions."""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Inventory Data Quality")
        self.geometry("1120x720")
        self.minsize(900, 560)
        self.transient(app.root)
        self.rows: list[dict] = []
        self.analysis: dict = {}
        self.keepers: dict[str, str] = {}
        self._dup_rows: list[dict] = []
        self._missing_rows: list[dict] = []
        self._invalid_rows: list[dict] = []
        self._enrich_dialog: EnrichPreviewDialog | None = None

        header = tk.Frame(self)
        header.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(header, text="Data quality & enrichment", font=("TkDefaultFont", 14, "bold")).pack(side="left")
        self.summary_label = tk.Label(header, text="Loading…", anchor="w", justify="left")
        self.summary_label.pack(side="left", padx=(14, 0))
        tk.Button(header, text="Close", command=self.destroy).pack(side="right")
        tk.Button(header, text="Bulk enrichment…", command=self.open_enrichment).pack(side="right", padx=6)
        tk.Button(header, text="Refresh report", command=self.reload_report).pack(side="right", padx=6)

        search_row = tk.Frame(self)
        search_row.pack(fill="x", padx=12, pady=(0, 6))
        tk.Label(search_row, text="Filter (UPC, product, brand, database):").pack(side="left")
        self.search_var = tk.StringVar()
        entry = ttk.Entry(search_row, textvariable=self.search_var, width=44)
        entry.pack(side="left", padx=6)
        self.search_var.trace_add("write", lambda *a: self._refresh_reports())
        tk.Label(search_row, text="Reports are read-only · enrichment never overwrites existing values",
                 fg="#666").pack(side="left", padx=(12, 0))

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.dup_tab = ttk.Frame(self.notebook)
        self.missing_tab = ttk.Frame(self.notebook)
        self.gs1_tab = ttk.Frame(self.notebook)
        self.notebook.add(self.dup_tab, text="Duplicates")
        self.notebook.add(self.missing_tab, text="Missing fields")
        self.notebook.add(self.gs1_tab, text="GS1 validation")
        self._build_duplicates_tab()
        self._build_missing_tab()
        self._build_gs1_tab()
        self.reload_report()

    # ------------------------------------------------------------------ data
    @property
    def allowed_categories(self) -> list[str]:
        try:
            return list(self.app.category_reg.list_categories())
        except Exception:
            return []

    def reload_report(self) -> dict:
        self.rows = self.app.data_quality_rows()
        labels = _labels_for(self.app)
        for r in self.rows:
            slug = r.get("db_slug") or r.get("_db_slug") or ""
            r["db_slug"] = slug
            r["db_label"] = r.get("db_label") or r.get("_db_label") or labels.get(slug, slug)
        self.analysis = dq.analyze_products(self.rows, labels)
        s = self.analysis["summary"]
        self.summary_label.configure(
            text=(f"{s['products']} products in {s['databases']} databases · "
                  f"{s['duplicate_groups']} duplicate UPC group(s) ({s['duplicate_rows']} rows) · "
                  f"missing vendor {s['missing']['vendor']}, cost {s['missing']['cost']}, "
                  f"category {s['missing']['category']} · invalid GS1 {s['invalid_gtins']}"))
        self._refresh_reports()
        return self.analysis

    def _matches_query(self, compact_or_rows) -> bool:
        q = self.search_var.get().strip().lower()
        if not q:
            return True
        values = []
        if isinstance(compact_or_rows, dict):
            values = compact_or_rows.values()
        else:
            values = compact_or_rows
        return any(q in str(v or "").lower() for v in values)

    def _refresh_reports(self) -> None:
        self._populate_duplicates()
        self._populate_missing()
        self._populate_gs1()

    # ------------------------------------------------------------ duplicates
    def _build_duplicates_tab(self):
        info = tk.Label(self.dup_tab, anchor="w", justify="left",
                        text=("Same UPC in multiple aisle databases. Choose a keeper, preview filling empty "
                              "fields from the keeper, move rows to another aisle, or explicitly remove a duplicate "
                              "(confirmation required; recorded in Undo history). Nothing is deleted automatically."))
        info.pack(fill="x", padx=8, pady=(8, 4))
        cols = ("upc", "db", "title", "qty", "vendor", "cost", "category", "keeper")
        headings = ("UPC", "Database", "Product", "Qty", "Vendor", "Cost", "Category", "Keeper")
        widths = (120, 110, 220, 45, 100, 60, 90, 70)
        wrap = tk.Frame(self.dup_tab)
        wrap.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        self.dup_tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="extended")
        for col, head, w in zip(cols, headings, widths):
            self.dup_tree.heading(col, text=head)
            self.dup_tree.column(col, width=w, anchor="w")
        ys = ttk.Scrollbar(wrap, orient="vertical", command=self.dup_tree.yview)
        self.dup_tree.configure(yscrollcommand=ys.set)
        ys.pack(side="right", fill="y")
        self.dup_tree.pack(side="left", fill="both", expand=True)
        self.dup_tree.bind("<<TreeviewSelect>>", lambda e: self._update_dup_buttons())
        actions = tk.Frame(self.dup_tab)
        actions.pack(fill="x", padx=8, pady=(0, 8))
        self.dup_open_btn = tk.Button(actions, text="Open product", command=self.open_selected_duplicate)
        self.dup_open_btn.pack(side="left")
        self.dup_keeper_btn = tk.Button(actions, text="Set keeper", command=self.set_selected_keeper)
        self.dup_keeper_btn.pack(side="left", padx=4)
        self.dup_fill_btn = tk.Button(actions, text="Fill blank fields from keeper…",
                                      command=self.fill_from_keeper)
        self.dup_fill_btn.pack(side="left", padx=4)
        self.dup_move_btn = tk.Button(actions, text="Move to aisle…",
                                      command=self.move_selected_duplicate_ui)
        self.dup_move_btn.pack(side="left", padx=4)
        self.dup_delete_btn = tk.Button(actions, text="Remove selected duplicates…",
                                        command=self.remove_selected_duplicate)
        self.dup_delete_btn.pack(side="left", padx=4)
        self.dup_status = tk.Label(actions, text="", fg="#666")
        self.dup_status.pack(side="left", padx=(10, 0))

    def _populate_duplicates(self):
        query = self.search_var.get().strip().lower()
        for iid in self.dup_tree.get_children():
            self.dup_tree.delete(iid)
        self._dup_rows = []
        for gi, group in enumerate(self.analysis.get("duplicates") or []):
            group_text = f"{group['upc']} {' '.join(str(r.get('title') or '') for r in group['rows'])}"
            if query and query not in group_text.lower() and not any(
                    query in str(r.get(k) or "").lower()
                    for r in group["rows"] for k in ("db_label", "title", "brand", "upc", "vendor", "category")):
                continue
            keeper = (self.keepers.get(group["upc"]) or group.get("keeper_slug")
                      or group["rows"][0]["db_slug"])
            for ri, row in enumerate(group["rows"]):
                if query and not self._matches_query([row.get(k) for k in (
                        "upc", "db_label", "title", "brand", "vendor", "category")]) \
                        and query not in group_text.lower():
                    continue
                iid = f"dup:{gi}:{ri}"
                is_keeper = row["db_slug"] == keeper
                self.dup_tree.insert("", "end", iid=iid, values=(
                    row["upc"], row["db_label"], row["title"], row["quantity_on_hand"],
                    row["vendor"], "" if row["cost"] is None else row["cost"],
                    row["category"], "★ keeper" if is_keeper else ""))
                self._dup_rows.append({"iid": iid, "group": group, "row": row, "is_keeper": is_keeper})
        self.dup_status.configure(text=f"{len(self.analysis.get('duplicates') or [])} duplicate group(s)")
        self._update_dup_buttons()

    def _selected_dup_entries(self) -> list[dict]:
        wanted = list(self.dup_tree.selection())
        by_iid = {e["iid"]: e for e in self._dup_rows}
        return [by_iid[iid] for iid in wanted if iid in by_iid]

    def _selected_dup_entry(self) -> dict | None:
        entries = self._selected_dup_entries()
        return entries[0] if entries else None

    def _update_dup_buttons(self):
        entries = self._selected_dup_entries()
        one = len(entries) == 1
        any_sel = bool(entries)
        for btn in (self.dup_open_btn, self.dup_keeper_btn, self.dup_fill_btn,
                    self.dup_move_btn):
            btn.configure(state="normal" if one else "disabled")
        self.dup_delete_btn.configure(state="normal" if any_sel else "disabled")

    def set_selected_keeper(self):
        entry = self._selected_dup_entry()
        if not entry:
            return
        group = entry["group"]
        self.keepers[group["upc"]] = entry["row"]["db_slug"]
        self._populate_duplicates()
        sel_iid = next((e["iid"] for e in self._dup_rows
                        if e["group"]["upc"] == group["upc"]
                        and e["row"]["db_slug"] == entry["row"]["db_slug"]), None)
        if sel_iid and self.dup_tree.exists(sel_iid):
            self.dup_tree.selection_set(sel_iid)
        self.dup_status.configure(text=f"Keeper for {group['upc']} = {entry['row']['db_label']}")

    def _raw_rows_for_group(self, group: dict) -> tuple[set[tuple[str, str]], dict[str, dict]]:
        group_keys = {(r["db_slug"], r["upc"]) for r in group["rows"]}
        raw_by_key = {dq.make_row_key(r): r for r in self.rows if dq.make_row_key(r) in group_keys}
        return group_keys, raw_by_key

    def fill_from_keeper(self):
        entry = self._selected_dup_entry()
        if not entry:
            return None
        group = entry["group"]
        dup = group["upc"]
        keeper_slug = (self.keepers.get(dup) or group.get("keeper_slug")
                       or group["rows"][0]["db_slug"])
        group_keys, _raw = self._raw_rows_for_group(group)
        target_keys = {k for k in group_keys if k[0] != keeper_slug}
        if not target_keys:
            self.dup_status.configure(text="Select a non-keeper duplicate row to fill.")
            return None
        proposals = dq.build_cross_aisle_preview(
            self.rows, target_keys=target_keys, fields=dq.ENRICH_FIELDS,
            source_slug=keeper_slug, allowed_categories=self.allowed_categories)
        if not proposals:
            self.dup_status.configure(text=f"No empty fields can be filled from keeper for {dup}.")
            messagebox.showinfo("Data quality", "No empty fields can be filled from the selected keeper.")
            return None
        return self._open_preview(proposals, source="cross-aisle", fields=list(dq.ENRICH_FIELDS),
                                  target_keys=target_keys, source_slug=keeper_slug,
                                  title=f"Fill from keeper — {dup}")

    def open_selected_duplicate(self):
        entry = self._selected_dup_entry()
        if not entry:
            return
        self.app.open_data_quality_product(entry["row"]["db_slug"], entry["row"]["upc"])

    def move_duplicate_to(self, dest_label: str, entry: dict | None = None) -> dict | None:
        entry = entry or self._selected_dup_entry()
        if not entry:
            return None
        row = entry["row"]
        slug = row["db_slug"]
        row_upc = row["upc"]
        dest_slug = app_db_slug(dest_label)
        if dest_slug == slug:
            messagebox.showerror("Move to aisle", "Choose a different destination database.")
            return None
        labels = list(sorted(self.app.registry.list_labels(), key=str.casefold))
        dest_match = next((l for l in labels if app_db_slug(l) == dest_slug), None)
        if not dest_match or not self.app.registry.exists(dest_match):
            messagebox.showerror("Move to aisle", f"Destination database '{dest_label}' was not found.")
            return None
        src_is_current = (slug == app_db_slug(self.app.label))
        src_db = self.app.db if src_is_current else self.app.registry.open(
            next((l for l in labels if app_db_slug(l) == slug), row["db_label"]))
        dest_db = self.app.registry.open(dest_match)
        try:
            before = src_db.get(row_upc)
            move_product_to_database(src_db, dest_db, row_upc)
            if self.app.cloud_agent is not None:
                try:
                    self.app.cloud_agent.enqueue_move(
                        slug, dest_slug, row_upc, base_rev=int((before or {}).get("rev") or 0))
                except Exception as exc:
                    self.app._log(f"Queued cloud move failed for {row_upc}: {exc}")
            self.app._log(f"Data quality: moved {row_upc} from '{row['db_label']}' to '{dest_match}'.")
        except Exception as exc:
            messagebox.showerror("Move failed", str(exc))
            self.app._log(f"Data quality move failed for {row_upc}: {exc}")
            return None
        finally:
            try:
                dest_db.close()
            except Exception:
                pass
            if not src_is_current:
                try:
                    src_db.close()
                except Exception:
                    pass
        if src_is_current:
            try:
                self.app.refresh_list()
            except Exception:
                pass
        self.reload_report()
        return {"ok": True, "upc": row_upc, "from": slug, "to": dest_slug}

    def move_selected_duplicate_ui(self):
        entry = self._selected_dup_entry()
        if not entry:
            return
        row = entry["row"]
        labels = [l for l in sorted(self.app.registry.list_labels(), key=str.casefold)
                  if app_db_slug(l) != row["db_slug"] and self.app.registry.exists(l)]
        if not labels:
            messagebox.showinfo("Move to aisle", "No other aisle database is available.")
            return
        dlg = _ChoiceDialog(self.app, "Move duplicate to another aisle database",
                            f"Move {row['upc']} ({row['title']}) from '{row['db_label']}' to:",
                            labels, lambda dest: self.move_duplicate_to(dest, entry=entry))
        return dlg

    def _delete_dup_entry(self, entry: dict) -> dict | None:
        row = entry["row"]
        slug = row["db_slug"]
        upc = row["upc"]
        labels = list(sorted(self.app.registry.list_labels(), key=str.casefold))
        src_is_current = (slug == app_db_slug(self.app.label))
        src_db = self.app.db if src_is_current else self.app.registry.open(
            next((l for l in labels if app_db_slug(l) == slug), row["db_label"]))
        try:
            before = src_db.get(upc)
            if before is None:
                return None
            src_db.delete(upc)
            if (not src_is_current) and self.app.cloud_agent is not None:
                try:
                    self.app.cloud_agent.enqueue_delete(slug, upc)
                except Exception as exc:
                    self.app._log(f"Queued cloud delete failed for {upc}: {exc}")
            self.app._log(f"Data quality: removed duplicate {upc} from '{row['db_label']}'.")
        finally:
            if not src_is_current:
                try:
                    src_db.close()
                except Exception:
                    pass
        return {"ok": True, "removed": upc, "db_slug": slug,
                "_src_is_current": src_is_current}

    def remove_duplicate(self, entry: dict | None = None, confirm: bool = True) -> dict | None:
        entry = entry or self._selected_dup_entry()
        if not entry:
            return None
        row = entry["row"]
        upc = row["upc"]
        if confirm:
            ok = messagebox.askyesno(
                "Remove duplicate product",
                f"Delete {upc} ({row['title'] or 'unknown'}) from database '{row['db_label']}'?\n\n"
                "This is recorded in Undo history (and queued for cloud sync when configured). "
                "Nothing else in this duplicate group is changed.")
            if not ok:
                return None
        res = self._delete_dup_entry(entry)
        if res is None:
            self.reload_report()
            return None
        current_changed = bool(res.pop("_src_is_current", False))
        if current_changed:
            try:
                self.app.refresh_list()
            except Exception:
                pass
        self.reload_report()
        return res

    def remove_selected_duplicate(self):
        entries = self._selected_dup_entries()
        if not entries:
            return None
        if len(entries) == 1:
            return self.remove_duplicate(entry=entries[0], confirm=True)
        lines = []
        for e in entries[:20]:
            row = e["row"]
            lines.append(f"• {row['upc']} ({row['title'] or 'unknown'}) from '{row['db_label']}'")
        if len(entries) > 20:
            lines.append(f"… and {len(entries) - 20} more")
        ok = messagebox.askyesno(
            "Remove duplicate products",
            f"Delete {len(entries)} selected duplicate row(s)?\n\n" + "\n".join(lines) +
            "\n\nEach deletion is recorded in Undo history (and queued for cloud sync when "
            "configured). Other rows in each duplicate group are not changed.")
        if not ok:
            return None
        removed: list[dict] = []
        current_changed = False
        for entry in entries:
            res = self._delete_dup_entry(entry)
            if res is None:
                continue
            if res.pop("_src_is_current", False):
                current_changed = True
            removed.append(res)
        if current_changed:
            try:
                self.app.refresh_list()
            except Exception:
                pass
        self.reload_report()
        if not removed:
            return None
        return {"ok": True, "removed": [r["removed"] for r in removed],
                "db_slugs": [r["db_slug"] for r in removed], "count": len(removed)}

    # ---------------------------------------------------------- missing fields
    def _build_missing_tab(self):
        top = tk.Frame(self.missing_tab)
        top.pack(fill="x", padx=8, pady=(8, 4))
        tk.Label(top, text="Missing field:").pack(side="left")
        self.missing_field_var = tk.StringVar(value="All")
        combo = ttk.Combobox(top, textvariable=self.missing_field_var, state="readonly",
                             values=["All", "vendor", "cost", "category"], width=14)
        combo.pack(side="left", padx=6)
        combo.bind("<<ComboboxSelected>>", lambda e: self._populate_missing())
        tk.Button(top, text="Open product", command=self.open_selected_missing).pack(side="left", padx=(12, 0))
        tk.Button(top, text="Bulk enrich selected…", command=self.enrich_selected_missing).pack(side="left", padx=6)
        tk.Button(top, text="Bulk enrich all…",
                  command=lambda: self.open_enrichment(target_rows=self._missing_rows)).pack(side="left", padx=4)
        self.missing_status = tk.Label(top, text="", fg="#666")
        self.missing_status.pack(side="left", padx=(10, 0))
        cols = ("db", "upc", "title", "missing", "vendor", "cost", "category", "qty")
        headings = ("Database", "UPC", "Product", "Missing", "Vendor", "Cost", "Category", "Qty")
        widths = (110, 120, 230, 130, 100, 60, 90, 45)
        wrap = tk.Frame(self.missing_tab)
        wrap.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.missing_tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="extended")
        for col, head, w in zip(cols, headings, widths):
            self.missing_tree.heading(col, text=head)
            self.missing_tree.column(col, width=w, anchor="w")
        ys = ttk.Scrollbar(wrap, orient="vertical", command=self.missing_tree.yview)
        self.missing_tree.configure(yscrollcommand=ys.set)
        ys.pack(side="right", fill="y")
        self.missing_tree.pack(side="left", fill="both", expand=True)
        self.missing_tree.bind("<Double-1>", lambda e: self.open_selected_missing())

    def _missing_source_rows(self) -> list[tuple[dict, list[str]]]:
        field = self.missing_field_var.get()
        fields = list(dq.MISSING_FIELDS) if field == "All" else [field]
        by_key: dict[tuple[str, str], tuple[dict, set[str]]] = {}
        for f in fields:
            for row in self.analysis.get("missing", {}).get(f, []):
                key = (row["db_slug"], row["upc"])
                if key not in by_key:
                    by_key[key] = (row, set())
                by_key[key][1].add(f)
        return [(row, sorted(missing, key=lambda x: list(dq.MISSING_FIELDS).index(x)))
                for row, missing in by_key.values()]

    def _populate_missing(self):
        query = self.search_var.get().strip().lower()
        for iid in self.missing_tree.get_children():
            self.missing_tree.delete(iid)
        self._missing_rows = []
        source = self._missing_source_rows()
        for idx, (compact, missing_fields) in enumerate(source):
            rowvals = [compact.get(k) for k in ("db_label", "upc", "title", "brand", "vendor", "category")]
            if query and not self._matches_query(rowvals):
                continue
            iid = f"miss:{idx}"
            missing_text = ", ".join(dq.FIELD_LABELS.get(f, f) for f in missing_fields)
            self.missing_tree.insert("", "end", iid=iid, values=(
                compact["db_label"], compact["upc"], compact["title"], missing_text,
                compact["vendor"], "" if compact["cost"] is None else compact["cost"],
                compact["category"], compact["quantity_on_hand"]))
            self._missing_rows.append({"iid": iid, "row": compact, "missing": missing_fields})
        self.missing_status.configure(text=f"{len(self._missing_rows)} product(s)")

    def _selected_missing_entries(self) -> list[dict]:
        sel = set(self.missing_tree.selection())
        return [e for e in self._missing_rows if e["iid"] in sel]

    def open_selected_missing(self):
        entries = self._selected_missing_entries()
        if not entries:
            return
        first = entries[0]["row"]
        self.app.open_data_quality_product(first["db_slug"], first["upc"])

    def _open_preview(self, proposals=None, *, source="cross-aisle", fields=None,
                      target_keys=None, source_slug=None, title="Bulk enrichment preview"):
        if self._enrich_dialog is not None:
            try:
                if self._enrich_dialog.winfo_exists():
                    self._enrich_dialog.destroy()
            except tk.TclError:
                pass
        dlg = EnrichPreviewDialog(self, self.app, self.rows, proposals=proposals,
                                  source=source, fields=fields or list(dq.ENRICH_FIELDS),
                                  target_keys=target_keys, source_slug=source_slug, title=title)
        self._enrich_dialog = dlg
        return dlg

    def open_enrichment(self, target_rows=None):
        target_keys = None
        if target_rows:
            target_keys = {(r["row"]["db_slug"], r["row"]["upc"]) if "row" in r
                           else (r["db_slug"], r["upc"]) for r in target_rows}
        return self._open_preview(source="cross-aisle", fields=list(dq.MISSING_FIELDS),
                                  target_keys=target_keys, title="Bulk enrichment preview")

    def enrich_selected_missing(self):
        entries = self._selected_missing_entries()
        if not entries:
            messagebox.showinfo("Data quality", "Select one or more rows to enrich first.")
            return None
        target_keys = {(e["row"]["db_slug"], e["row"]["upc"]) for e in entries}
        missing_fields = set()
        for e in entries:
            missing_fields.update(e["missing"])
        fields = [f for f in dq.ENRICH_FIELDS if f in missing_fields] or list(dq.MISSING_FIELDS)
        return self._open_preview(source="cross-aisle", fields=fields, target_keys=target_keys,
                                  title=f"Bulk enrichment preview — {len(entries)} selected product(s)")

    # ------------------------------------------------------------- GS1 tab
    def _build_gs1_tab(self):
        top = tk.Frame(self.gs1_tab)
        top.pack(fill="x", padx=8, pady=(8, 4))
        tk.Label(top, text=("GS1 check digit / length validation (reported only; scans/imports are not blocked). "
                            "Jump to a product to correct its code manually."),
                 fg="#444").pack(side="left")
        tk.Button(top, text="Open product", command=self.open_selected_invalid).pack(side="right")
        cols = ("db", "upc", "title", "issue", "expected")
        headings = ("Database", "UPC / PLU", "Product", "Issue", "Expected check digit")
        widths = (120, 140, 280, 260, 120)
        wrap = tk.Frame(self.gs1_tab)
        wrap.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.gs1_tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse")
        for col, head, w in zip(cols, headings, widths):
            self.gs1_tree.heading(col, text=head)
            self.gs1_tree.column(col, width=w, anchor="w")
        ys = ttk.Scrollbar(wrap, orient="vertical", command=self.gs1_tree.yview)
        self.gs1_tree.configure(yscrollcommand=ys.set)
        ys.pack(side="right", fill="y")
        self.gs1_tree.pack(side="left", fill="both", expand=True)
        self.gs1_tree.bind("<Double-1>", lambda e: self.open_selected_invalid())
        self.gs1_status = tk.Label(self.gs1_tab, text="", fg="#666", anchor="w")
        self.gs1_status.pack(fill="x", padx=8, pady=(0, 6))

    def _populate_gs1(self):
        query = self.search_var.get().strip().lower()
        for iid in self.gs1_tree.get_children():
            self.gs1_tree.delete(iid)
        self._invalid_rows = []
        for idx, rec in enumerate(self.analysis.get("invalid_gtins") or []):
            vals = [rec.get(k) for k in ("db_label", "upc", "title", "brand")]
            if query and not self._matches_query(vals):
                continue
            iid = f"gs1:{idx}"
            gs = rec.get("gs1") or {}
            self.gs1_tree.insert("", "end", iid=iid, values=(
                rec["db_label"], rec["upc"], rec["title"], gs.get("reason", ""),
                "" if gs.get("expected") is None else gs.get("expected")))
            self._invalid_rows.append({"iid": iid, "row": rec})
        self.gs1_status.configure(text=f"{len(self._invalid_rows)} invalid GS1 code(s)")

    def _selected_invalid_entry(self):
        sel = self.gs1_tree.selection()
        if not sel:
            return None
        return next((e for e in self._invalid_rows if e["iid"] == sel[0]), None)

    def open_selected_invalid(self):
        entry = self._selected_invalid_entry()
        if not entry:
            return
        self.app.open_data_quality_product(entry["row"]["db_slug"], entry["row"]["upc"])


class _ChoiceDialog(tk.Toplevel):
    """Small combobox picker used for move-to-aisle actions."""

    def __init__(self, app, title, prompt, choices, on_choose):
        super().__init__(app.root)
        self.app = app
        self.title(title)
        self.transient(app.root)
        self.on_choose = on_choose
        frame = tk.Frame(self, padx=14, pady=12)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=prompt, wraplength=480, justify="left").pack(anchor="w")
        self.var = tk.StringVar(value=choices[0])
        self.combo = ttk.Combobox(frame, textvariable=self.var, values=choices,
                                  state="readonly", width=40)
        self.combo.pack(fill="x", pady=(8, 8))
        btns = tk.Frame(frame)
        btns.pack(fill="x")
        self.ok_btn = tk.Button(btns, text="Move", command=self._choose)
        self.ok_btn.pack(side="right")
        tk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=6)
        self.choices = list(choices)

    def _choose(self):
        dest = self.var.get()
        self.destroy()
        return self.on_choose(dest) if dest else None


class EnrichPreviewDialog(tk.Toplevel):
    """Choose source/fields/scope, preview, then apply only empty fields."""

    def __init__(self, owner: DataQualityDialog, app, rows, *, proposals=None,
                 source="cross-aisle", fields=None, target_keys=None, source_slug=None,
                 title="Bulk enrichment preview"):
        super().__init__(app.root)
        self.owner = owner
        self.app = app
        self.rows = rows
        self.target_keys = set(target_keys) if target_keys else None
        self.source_slug = source_slug
        self.title(title)
        self.geometry("1040x620")
        self.minsize(820, 480)
        self.transient(app.root)
        self.proposals: list[dict] = []
        self.background = True
        self.allowed_categories = owner.allowed_categories
        labels = _labels_for(app)
        self.db_labels = labels
        # controls
        controls = tk.Frame(self, padx=10, pady=8)
        controls.pack(fill="x")
        src_row = tk.Frame(controls)
        src_row.pack(fill="x", pady=(0, 4))
        tk.Label(src_row, text="Source:").pack(side="left")
        self.source_var = tk.StringVar(value=source)
        self.source_combo = ttk.Combobox(src_row, textvariable=self.source_var, state="readonly",
                                         values=["cross-aisle", "external"], width=16)
        self.source_combo.pack(side="left", padx=6)
        tk.Label(src_row, text="(cross-aisle = same UPC in another aisle DB; external = online lookup chain)").pack(side="left")
        field_row = tk.Frame(controls)
        field_row.pack(fill="x", pady=(0, 4))
        tk.Label(field_row, text="Fields (only empty target fields are filled):").pack(anchor="w")
        fields_row2 = tk.Frame(controls)
        fields_row2.pack(fill="x")
        chosen = set(fields or dq.MISSING_FIELDS)
        self.field_vars: dict[str, tk.BooleanVar] = {}
        for i, field in enumerate(dq.ENRICH_FIELDS):
            var = tk.BooleanVar(value=(field in chosen))
            cb = tk.Checkbutton(fields_row2, text=dq.FIELD_LABELS.get(field, field), variable=var)
            cb.grid(row=i // 4, column=i % 4, sticky="w", padx=(0, 14))
            self.field_vars[field] = var
        scope_row = tk.Frame(controls)
        scope_row.pack(fill="x", pady=(4, 0))
        tk.Label(scope_row, text="Database scope:").pack(anchor="w")
        scope_wrap = tk.Frame(controls)
        scope_wrap.pack(fill="x")
        self.scope_vars: dict[str, tk.BooleanVar] = {}
        # scope over every known database label; default all checked
        scope_labels = sorted(labels.values(), key=lambda s: s.lower())
        for i, label in enumerate(scope_labels):
            slug = app_db_slug(label)
            var = tk.BooleanVar(value=True)
            tk.Checkbutton(scope_wrap, text=label, variable=var).grid(
                row=i // 5, column=i % 5, sticky="w", padx=(0, 14))
            self.scope_vars[slug] = var
        self.notice_label = tk.Label(self, text="Preview only fills empty fields; existing values are never overwritten.",
                                     anchor="w", padx=10, fg="#555")
        self.notice_label.pack(fill="x")
        # results tree
        wrap = tk.Frame(self, padx=10, pady=4)
        wrap.pack(fill="both", expand=True)
        cols = ("db", "upc", "title", "fills", "source")
        headings = ("Database", "UPC", "Product", "Would fill", "Source")
        widths = (110, 120, 240, 360, 140)
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="extended")
        for col, head, w in zip(cols, headings, widths):
            self.tree.heading(col, text=head)
            self.tree.column(col, width=w, anchor="w")
        ys = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ys.set)
        ys.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_apply_label())
        actions = tk.Frame(self, padx=10, pady=10)
        actions.pack(fill="x")
        self.preview_btn = tk.Button(actions, text="Preview", command=self.run_preview)
        self.preview_btn.pack(side="left")
        tk.Button(actions, text="Select all", command=self.select_all).pack(side="left", padx=4)
        tk.Button(actions, text="Clear selection", command=self.clear_selection).pack(side="left", padx=4)
        self.apply_btn = tk.Button(actions, text="Apply selected (0)", command=self.apply_selected,
                                   state="disabled")
        self.apply_btn.pack(side="left", padx=(12, 0))
        tk.Button(actions, text="Close", command=self.destroy).pack(side="right")
        self.status_label = tk.Label(actions, text="", fg="#666")
        self.status_label.pack(side="left", padx=(12, 0))
        if proposals is not None:
            self._populate_preview(proposals, notice=f"{len(proposals)} proposal(s) ready (previewed).")
        else:
            self.status_label.configure(text="Choose source/fields/scope, then Preview.")

    def _selected_fields(self) -> list[str]:
        return [f for f in dq.ENRICH_FIELDS if self.field_vars[f].get()]

    def _selected_scope_slugs(self) -> set[str] | None:
        chosen = {slug for slug, var in self.scope_vars.items() if var.get()}
        if not chosen:
            return set()
        if len(chosen) >= len(self.scope_vars):
            return None
        return chosen

    def _target_keys_for_run(self) -> set[tuple[str, str]] | None:
        keys = set(self.target_keys) if self.target_keys is not None else None
        scope = self._selected_scope_slugs()
        if scope is not None:
            if keys is not None:
                keys = {(s, u) for (s, u) in keys if s in scope}
            else:
                keys = {(r["db_slug"], r["upc"]) for r in self.rows if r["db_slug"] in scope}
        return keys

    def run_preview(self, background: bool | None = None):
        source = self.source_var.get().strip()
        fields = self._selected_fields()
        if not fields:
            self.notice_label.configure(text="Choose at least one field before previewing.")
            return None
        target_keys = self._target_keys_for_run()
        if target_keys is not None and not target_keys:
            self._populate_preview([], notice="No target rows match the selected database scope.")
            return []
        if source == "cross-aisle":
            proposals = dq.build_cross_aisle_preview(
                self.rows, target_keys=target_keys, fields=fields,
                source_slug=self.source_slug, allowed_categories=self.allowed_categories)
            self._populate_preview(proposals, notice=f"{len(proposals)} cross-aisle proposal(s) ready.")
            return proposals
        # external lookup chain (network). Run on a worker thread by default so Tk stays responsive.
        candidates = dq.enrich_targets(self.rows, target_keys=target_keys, fields=fields)
        upcs = list(dict.fromkeys([str(r["upc"]).strip() for r in candidates if str(r.get("upc") or "").strip()]))
        truncated = len(upcs) > 50
        upcs = upcs[:50]
        if not upcs:
            self._populate_preview([], notice="No target rows have empty selected fields.")
            return []
        use_thread = self.background if background is None else background
        self.preview_btn.configure(state="disabled")
        self.apply_btn.configure(state="disabled")
        self.notice_label.configure(
            text=f"Looking up {len(upcs)} UPC(s)…" + (" (first 50 only; refine scope/targets for more)" if truncated else ""))

        result_q: queue.Queue = queue.Queue()

        def worker():
            lookups: dict[str, dict] = {}
            errors: list[dict] = []
            for upc in upcs:
                try:
                    from inventory_db import lookup_chain
                    info, hits, had_error = lookup_chain(upc)
                    found = bool(info.get("lookup_status") == "found")
                    lookups[upc] = {"found": found, "source": (hits[0] if hits else ""),
                                    "info": info if found else {}, "had_error": bool(had_error)}
                    if had_error and not found:
                        errors.append({"upc": upc, "error": "lookup request failed"})
                except Exception as exc:
                    errors.append({"upc": upc, "error": str(exc)})
            result_q.put((lookups, errors))

        if use_thread:
            self._poll_external(result_q, target_keys, fields, upcs, truncated)
            threading.Thread(target=worker, daemon=True).start()
            return None
        worker()
        lookups, errors = result_q.get_nowait()
        return self._finish_external(lookups, target_keys, fields, upcs, truncated, errors)

    def _poll_external(self, result_q, target_keys, fields, upcs, truncated):
        if not self.winfo_exists():
            return
        try:
            lookups, errors = result_q.get_nowait()
        except queue.Empty:
            self.after(50, lambda: self._poll_external(
                result_q, target_keys, fields, upcs, truncated))
            return
        self._finish_external(lookups, target_keys, fields, upcs, truncated, errors)

    def _finish_external(self, lookups, target_keys, fields, upcs, truncated, errors):
        proposals = dq.build_external_preview(
            self.rows, lookups, target_keys=target_keys, fields=fields,
            allowed_categories=self.allowed_categories)
        self.preview_btn.configure(state="normal")
        note = f"{len(proposals)} external proposal(s) from {len(upcs)} UPC lookup(s)."
        if truncated:
            note += " Limited to first 50 UPCs — refine scope/targets for more."
        if errors:
            note += f" {len(errors)} lookup error(s)."
        self._populate_preview(proposals, notice=note)
        return proposals

    def _populate_preview(self, proposals: list[dict], notice: str = "") -> None:
        self.proposals = list(proposals or [])
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        iids = []
        for idx, prop in enumerate(self.proposals):
            iid = f"p{idx}"
            iids.append(iid)
            self.tree.insert("", "end", iid=iid, values=(
                prop["db_label"], prop["upc"], prop["title"],
                dq.describe_proposal(prop), prop.get("source", "")))
        if iids:
            self.tree.selection_set(iids)
        self.notice_label.configure(text=notice or f"{len(self.proposals)} proposal(s).")
        self._update_apply_label()

    def _update_apply_label(self):
        count = len(self.tree.selection())
        self.apply_btn.configure(
            state="normal" if count and self.proposals else "disabled",
            text=f"Apply selected ({count})")

    def select_all(self):
        iids = list(self.tree.get_children())
        if iids:
            self.tree.selection_set(iids)
        self._update_apply_label()

    def clear_selection(self):
        self.tree.selection_remove(*self.tree.get_children())
        self._update_apply_label()

    def apply_selected(self):
        sel = list(self.tree.selection())
        if not sel:
            return None
        chosen = []
        for iid in sel:
            if iid.startswith("p"):
                try:
                    idx = int(iid[1:])
                    if 0 <= idx < len(self.proposals):
                        chosen.append(self.proposals[idx])
                except ValueError:
                    continue
        if not chosen:
            return None
        res = self.app.apply_data_quality_proposals(
            chosen, allowed_categories=self.allowed_categories)
        msg = (f"Applied {res.get('applied_rows', 0)} row(s), "
               f"{res.get('applied_fields', 0)} empty field(s) filled; "
               f"skipped {res.get('skipped', 0)} (existing or stale); "
               f"errors {len(res.get('errors', []))}")
        self.status_label.configure(text=msg)
        self.notice_label.configure(text=msg)
        if self.owner is not None and self.owner.winfo_exists():
            self.owner.reload_report()
        return res
