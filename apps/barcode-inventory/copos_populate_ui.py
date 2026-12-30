"""Desktop inventory "Populate from CoPOS…" dialog.

Read-only lookup against the cloud CoPOS database (via WorkflowClient) with an
optional local fallback reading ../copos-sim/copos-sim.db through
../copos-bridge/translator.py. Preview is per UPC and field; Apply goes through
the normal inventory update path (_save_product / update_fields) so local undo,
cloud conflict checks and activity logging remain in force.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import tkinter as tk
from tkinter import ttk

from inventory_db import slugify

LOOKUP_FIELDS = [
    {"key": "title", "label": "Title", "optional_default_off": False},
    {"key": "brand", "label": "Brand", "optional_default_off": False},
    {"key": "vendor", "label": "Vendor", "optional_default_off": False},
    {"key": "category", "label": "Category", "optional_default_off": False},
    {"key": "size", "label": "Size", "optional_default_off": False},
    {"key": "srp", "label": "SRP", "optional_default_off": False},
    {"key": "cost", "label": "Cost", "optional_default_off": False},
    {"key": "qty_on_hand", "label": "Qty", "optional_default_off": True},
]
LOOKUP_FIELD_TO_COLUMN = {
    "title": "title", "brand": "brand", "vendor": "vendor", "category": "category",
    "size": "size", "srp": "srp", "cost": "cost", "qty_on_hand": "quantity_on_hand",
}
MODE_LABELS = {"keep": "Keep", "fill": "Fill empty", "overwrite": "Overwrite"}
MODE_KEYS = {v: k for k, v in MODE_LABELS.items()}


def copos_lookup_fields() -> list[dict]:
    return [dict(f) for f in LOOKUP_FIELDS]


def parse_upc_list(text) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in re.split(r"[\s,;]+", str(text or "")):
        upc = raw.strip().lstrip("'")
        if not upc or upc in seen:
            continue
        seen.add(upc)
        out.append(upc)
    return out


def _clean(value) -> str:
    return " ".join(str("" if value is None else value).split()).strip()


def _clean_size(value) -> str:
    return _clean(value)[:20].strip()


def _price(value):
    if value is None or value == "":
        return None
    try:
        n = float(str(value).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    if n != n or n in (float("inf"), float("-inf")):
        return None
    return round(n, 2)


def _int_qty(value):
    if value is None or value == "":
        return None
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return None


def _mapped_category(code, categories, reverse_categories, category_description):
    raw = _clean(code)
    if not raw:
        return "", False, False
    upper = raw.upper()
    mapped = ""
    direct = False
    rev = reverse_categories or {}
    if isinstance(rev, dict) and upper in rev and _clean(rev[upper]):
        mapped = _clean(rev[upper]); direct = True
    elif _clean(category_description):
        mapped = _clean(category_description)
    if not mapped:
        return "", False, direct
    preset = [str(c) for c in (categories or []) if str(c)]
    if preset:
        match = next((c for c in preset if _clean(c).lower() == mapped.lower()), "")
        if match:
            return match, False, direct
        return "", True, direct
    return mapped, False, direct


def copos_lookup_candidate(item: dict | None, local: dict | None = None,
                           categories=None, reverse_categories=None,
                           category_description: str = "") -> dict:
    """Field-by-field current vs CoPOS candidate values (mirrors web plan.js)."""
    it = item or {}
    cat_val, cat_unmapped, cat_direct = _mapped_category(
        it.get("category_code"), categories, reverse_categories, category_description)
    copos_qty = _int_qty(it.get("qty_on_hand"))
    copos_vals = {
        "title": _clean(it.get("description")),
        "brand": _clean(it.get("brand_code")),
        "vendor": _clean(it.get("vendor_code")),
        "category": cat_val,
        "size": _clean_size(it.get("pack_size")),
        "srp": _price(it.get("unit_srp")),
        "cost": _price(it.get("unit_cost")),
        "qty_on_hand": copos_qty,
    }
    local_row = local if isinstance(local, dict) else None
    local_qty = max(0, int(float(local_row.get("quantity_on_hand") or 0))) if local_row else None
    local_vals = {
        "title": _clean(local_row.get("title")) if local_row else "",
        "brand": _clean(local_row.get("brand")) if local_row else "",
        "vendor": _clean(local_row.get("vendor")) if local_row else "",
        "category": _clean(local_row.get("category")) if local_row else "",
        "size": _clean_size(local_row.get("size")) if local_row else "",
        "srp": _price(local_row.get("srp")) if local_row else None,
        "cost": _price(local_row.get("cost")) if local_row else None,
        "qty_on_hand": local_qty,
    }
    fields: dict[str, dict] = {}
    for fdef in LOOKUP_FIELDS:
        key = fdef["key"]
        cv = copos_vals[key]
        lv = local_vals[key]
        if key == "qty_on_hand":
            has_copos = cv is not None
            has_current = local_row is not None and local_qty > 0
            differs = bool(has_copos and (local_row is None or cv != local_qty))
        elif key in ("srp", "cost"):
            has_copos = cv is not None and cv != 0
            has_current = lv is not None and lv != 0
            differs = bool(has_copos and (not has_current or abs(float(cv) - float(lv)) > 0.0005))
        else:
            has_copos = bool(cv)
            has_current = bool(lv)
            differs = bool(has_copos and (not has_current or cv.lower() != lv.lower()))
        fields[key] = {
            "key": key, "label": fdef["label"], "current": lv, "copos": cv,
            "has_copos": has_copos, "has_current": has_current, "differs": differs,
            "optional_default_off": bool(fdef.get("optional_default_off")),
        }
    return {
        "candidates": fields,
        "copos_category_mapped": bool(cat_direct),
        "category_unmapped": bool(cat_unmapped),
        "copos_category_code": _clean(it.get("category_code")),
        "copos": {
            "item_code": _clean(it.get("item_code") or it.get("code") or ""),
            "alt_code": _clean(it.get("alt_code") or ""),
            "description": _clean(it.get("description")),
            "category_code": _clean(it.get("category_code")),
            "brand_code": _clean(it.get("brand_code")),
            "vendor_code": _clean(it.get("vendor_code")),
            "pack_size": _clean(it.get("pack_size")),
            "unit_srp": _price(it.get("unit_srp")),
            "unit_cost": _price(it.get("unit_cost")),
            "qty_on_hand": copos_qty,
        },
    }


def copos_apply_plan(item: dict, decisions: dict | None = None) -> dict:
    """Build PATCH/update_fields payload from per-field decisions (mirrors web)."""
    local = item.get("local") if isinstance(item, dict) else None
    if not isinstance(local, dict):
        return {"ok": False, "error": "UPC is not in the target inventory database.", "fields": {}, "base_fields": {}, "skipped": []}
    candidates = item.get("candidates") or {}
    fields: dict = {}
    base_fields: dict = {}
    skipped: list[str] = []
    decisions = decisions or {}
    for fdef in LOOKUP_FIELDS:
        key = fdef["key"]
        decision = decisions.get(key) or {}
        if not decision.get("checked"):
            continue
        mode = str(decision.get("mode") or "keep")
        if mode not in ("fill", "overwrite"):
            continue
        cand = candidates.get(key) or {}
        if not cand.get("has_copos"):
            skipped.append(key); continue
        if mode == "fill" and cand.get("has_current"):
            skipped.append(key); continue
        if key == "qty_on_hand":
            new_qty = max(0, int(float(cand.get("copos") or 0)))
            old_qty = max(0, int(float(local.get("quantity_on_hand") or 0)))
            if new_qty == old_qty:
                skipped.append(key); continue
            old_back = max(0, int(float(local.get("back_stock") or 0)))
            new_back = min(old_back, new_qty)
            new_shelf = max(0, new_qty - new_back)
            fields.update({"quantity_on_hand": new_qty, "shelf_stock": new_shelf, "back_stock": new_back})
            base_fields.update({
                "quantity_on_hand": old_qty,
                "shelf_stock": max(0, int(float(local.get("shelf_stock") or 0))),
                "back_stock": old_back,
            })
            continue
        col = LOOKUP_FIELD_TO_COLUMN[key]
        value = cand.get("copos")
        if key in ("srp", "cost"):
            value = None if value is None or value == "" else float(value)
        else:
            value = "" if value is None else str(value)
        current = local.get(col)
        if key in ("srp", "cost"):
            a = None if current is None or current == "" else float(current)
            if (a is None and value is None) or (a is not None and value is not None and abs(a - value) <= 0.0005):
                skipped.append(key); continue
        elif _clean(current).lower() == _clean(value).lower():
            skipped.append(key); continue
        fields[col] = value
        base_fields[col] = current
    if not fields:
        return {"ok": False, "error": "No checked fields would change.", "fields": {}, "base_fields": {}, "skipped": skipped}
    return {"ok": True, "error": "", "fields": fields, "base_fields": base_fields, "skipped": skipped}


def default_decisions(item: dict, fields=None, can_edit_meta: bool = True) -> dict:
    out: dict = {}
    candidates = item.get("candidates") or {}
    for fdef in (fields or LOOKUP_FIELDS):
        key = fdef.get("key")
        if not key:
            continue
        cand = candidates.get(key) or {}
        allowed = can_edit_meta or key == "qty_on_hand"
        has = bool(cand.get("has_copos") and allowed)
        if not has or fdef.get("optional_default_off") or key == "qty_on_hand":
            out[key] = {"checked": False, "mode": "keep"}
        elif cand.get("has_current"):
            out[key] = {"checked": True, "mode": "keep"}
        else:
            out[key] = {"checked": True, "mode": "fill"}
    return out


def load_translator_module(app=None):
    """Import sibling copos-bridge/translator.py for the local read-only fallback."""
    repo = Path(__file__).resolve().parent
    candidates = []
    env_dir = os.environ.get("COPOS_BRIDGE_DIR")
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    candidates += [repo.parent / "copos-bridge", repo / "copos-bridge"]
    for cand in candidates:
        if (cand / "translator.py").is_file():
            path = str(cand.resolve())
            if path not in sys.path:
                sys.path.insert(0, path)
            import translator  # type: ignore
            return translator
    raise RuntimeError("copos-bridge/translator.py not found next to barcode-inventory.")


def local_sim_db_path(translator) -> str:
    env_path = os.environ.get("COPOS_SIM_DB")
    if env_path:
        return str(Path(env_path).expanduser())
    return translator.default_sim_db_path()


def _upc_candidates(raw_code) -> list[str]:
    raw = _clean(raw_code).lstrip("'")
    if not raw:
        return []
    out: list[str] = []

    def add(v):
        v = _clean(v)
        if v and v not in out:
            out.append(v)

    add(raw)
    if raw.isdigit():
        stripped = raw.lstrip("0")
        for n in (8, 12, 13, 14):
            if len(raw) >= n:
                add(raw[-n:])
        if len(raw) == 12:
            add("0" + raw)
        if len(raw) == 13 and raw.startswith("0"):
            add(raw[1:])
        if stripped and 1 <= len(stripped) <= 7:
            add("." + stripped)
    return out


def build_lookup_item(input_upc: str, db_label: str, db_slug: str,
                      local_row: dict | None, copos_entry: dict | None,
                      categories=None, reverse_categories=None,
                      fields_meta=None) -> dict:
    entry = copos_entry or {}
    copos_item = entry.get("item")
    fields_meta = fields_meta or copos_lookup_fields()
    candidate = None
    if copos_item:
        candidate = copos_lookup_candidate(
            copos_item, local_row, categories=categories,
            reverse_categories=reverse_categories,
            category_description=entry.get("category_description") or "",
        )
    local = None
    if isinstance(local_row, dict):
        local = {
            "upc": local_row.get("upc") or input_upc,
            "db_slug": db_slug,
            "title": local_row.get("title") or "",
            "brand": local_row.get("brand") or "",
            "vendor": local_row.get("vendor") or "",
            "category": local_row.get("category") or "",
            "size": local_row.get("size") or "",
            "srp": _price(local_row.get("srp")),
            "cost": _price(local_row.get("cost")),
            "quantity_on_hand": max(0, int(float(local_row.get("quantity_on_hand") or 0))),
            "shelf_stock": max(0, int(float(local_row.get("shelf_stock") or 0))),
            "back_stock": max(0, int(float(local_row.get("back_stock") or 0))),
            "rev": int(local_row.get("rev") or 0),
            "updated_at": local_row.get("updated_at") or "",
            "updated_by": local_row.get("updated_by") or "",
        }
    status = "missing"
    if local and copos_item:
        status = "matched"
    elif copos_item:
        status = "not_in_inventory"
    elif local:
        status = "not_in_copos"
    warnings: list[str] = []
    if not local:
        warnings.append(f"UPC not found in {db_label or 'the target database'} — add it with a scan first.")
    if not copos_item:
        warnings.append("UPC not found in the CoPOS source database.")
    if candidate and candidate.get("category_unmapped"):
        warnings.append(f"CoPOS category code {candidate.get('copos_category_code') or '(blank)'} is not mapped to a preset inventory category.")
    match_count = int(entry.get("match_count") or 0)
    if match_count > 1:
        warnings.append(f"Multiple CoPOS rows matched this UPC ({match_count}); showing the first match.")
    return {
        "input_upc": input_upc,
        "upc": (local or {}).get("upc") or input_upc,
        "db_slug": db_slug,
        "db_label": db_label,
        "status": status,
        "match_method": entry.get("match_method") or "",
        "match_count": match_count,
        "local": local,
        "copos": candidate.get("copos") if candidate else None,
        "candidates": candidate.get("candidates") if candidate else None,
        "copos_category_mapped": bool(candidate and candidate.get("copos_category_mapped")),
        "copos_category_code": (candidate or {}).get("copos_category_code", ""),
        "category_unmapped": bool(candidate and candidate.get("category_unmapped")),
        "warnings": warnings,
    }


def _fmt_value(key: str, value) -> str:
    if value is None or value == "":
        return "—"
    if key in ("srp", "cost"):
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            return str(value)
    if key == "qty_on_hand":
        try:
            return str(int(float(value)))
        except (TypeError, ValueError):
            return str(value)
    return str(value)


class CoposPopulateDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Populate from CoPOS…")
        self.transient(app.root)
        self.geometry("960x510")
        self.minsize(860, 460)
        self.can_edit_meta = bool(app._workflow_perm("canEditProductMetadata", True))
        self.labels = list(app._workflow_allowed_labels(sorted(app.registry.list_labels(), key=str.casefold)))
        if app.label and app.label not in self.labels and app._workflow_access_label(app.label) != "none":
            self.labels.append(app.label)
        if not self.labels:
            self.labels = [app.label]
        self.default_label = app.label if app.label in self.labels else self.labels[0]
        self.live_mode = bool(getattr(app, "live_mode", False))
        if self.live_mode:
            self.labels = [self.default_label]
        self.items: list[dict] = []
        self.fields_meta: list[dict] = []
        self.decisions: list[dict] = []
        self.current_index: int | None = None
        self._field_widgets: dict[str, dict] = {}
        self._loading_fields = False
        self._source = ""
        self._build_ui()
        codes = []
        try:
            codes = list(app._selected_codes() or [])
        except Exception:
            codes = []
        if codes:
            self.upc_text.insert("1.0", "\n".join(codes))
            self._set_status(f"Selected {len(codes)} product(s) prefilled — click Look up in CoPOS.")
        else:
            self._set_status("Enter one or more UPCs, or select a product first, then click Look up in CoPOS.")
        self.protocol("WM_DELETE_WINDOW", self._close)
        try:
            self.grab_set()
        except tk.TclError:
            pass

    # -- UI ----------------------------------------------------------------
    def _build_ui(self):
        wrap = ttk.Frame(self, padding=8)
        wrap.pack(fill="both", expand=True)
        top = ttk.Frame(wrap)
        top.pack(fill="x")
        ttk.Label(top, text="Target DB:").pack(side="left")
        self.target_var = tk.StringVar(value=self.default_label)
        self.target_combo = ttk.Combobox(top, textvariable=self.target_var, values=self.labels,
                                         state="readonly", width=18)
        self.target_combo.pack(side="left", padx=(5, 10))
        self.local_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Use local copy (read-only fallback)",
                        variable=self.local_only_var).pack(side="left")

        upc_row = ttk.Frame(wrap)
        upc_row.pack(fill="x", pady=(6, 0))
        ttk.Label(upc_row, text="UPC / EAN list (one per line or comma-separated):").pack(anchor="w")
        self.upc_text = tk.Text(upc_row, height=2, wrap="word")
        self.upc_text.pack(fill="x", pady=(3, 0))

        btns = ttk.Frame(wrap)
        btns.pack(fill="x", pady=(6, 0))
        self.lookup_btn = ttk.Button(btns, text="Look up in CoPOS", command=self.lookup)
        self.lookup_btn.pack(side="left")
        self.apply_all_btn = ttk.Button(btns, text="Apply all ready", command=self.apply_all_ready, state="disabled")
        self.apply_all_btn.pack(side="left", padx=(6, 0))
        self.source_var = tk.StringVar(value="")
        self.source_label = ttk.Label(btns, textvariable=self.source_var)
        self.source_label.pack(side="left", padx=(10, 0))

        self.status_var = tk.StringVar(value="")
        self.status_label = ttk.Label(wrap, textvariable=self.status_var, wraplength=720)
        self.status_label.pack(fill="x", pady=(4, 3))

        body = ttk.Frame(wrap)
        body.pack(fill="both", expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, minsize=450, weight=0)
        body.columnconfigure(1, weight=1)
        left = ttk.Frame(body, padding=(0, 0, 6, 0))
        right = ttk.Frame(body, padding=(6, 0, 0, 0))
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        cols = ("upc", "status", "target", "product")
        tree_frame = ttk.Frame(left)
        tree_frame.pack(fill="both", expand=True)
        self.items_tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=5, selectmode="browse")
        for col, label, width in (
            ("upc", "UPC", 112), ("status", "Status", 64), ("target", "Target DB", 70),
            ("product", "Product", 160),
        ):
            self.items_tree.heading(col, text=label)
            self.items_tree.column(col, width=width, anchor="w", stretch=(col == "product"))
        item_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.items_tree.yview)
        self.items_tree.configure(yscrollcommand=item_scroll.set)
        self.items_tree.pack(side="left", fill="both", expand=True)
        item_scroll.pack(side="right", fill="y")
        self.items_tree.bind("<<TreeviewSelect>>", self._on_item_select)

        item_tools = ttk.Frame(left)
        item_tools.pack(fill="x", pady=(4, 0))
        ttk.Label(item_tools, text="Selected item target DB:").pack(side="left")
        self.item_target_var = tk.StringVar(value=self.default_label)
        self.item_target_combo = ttk.Combobox(item_tools, textvariable=self.item_target_var,
                                              values=self.labels, state="readonly", width=16)
        self.item_target_combo.pack(side="left", padx=(5, 0))
        self.item_target_combo.bind("<<ComboboxSelected>>", self._on_item_target_change)

        self.item_note_var = tk.StringVar(value="")
        ttk.Label(left, textvariable=self.item_note_var, wraplength=290).pack(fill="x", pady=(4, 0))

        self.fields_frame = ttk.Frame(right)
        self.fields_frame.pack(fill="both", expand=True)
        self._render_empty_fields()

        footer = ttk.Frame(wrap)
        footer.pack(fill="x", pady=(6, 0))
        self.apply_current_btn = ttk.Button(footer, text="Apply selected item",
                                            command=self.apply_current, state="disabled")
        self.apply_current_btn.pack(side="left")
        ttk.Label(footer, text="Normal inventory update path (undo, activity log, conflict checks).").pack(side="left", padx=(8, 0))
        ttk.Button(footer, text="Close", command=self._close).pack(side="right")

    def _render_empty_fields(self):
        for child in self.fields_frame.winfo_children():
            child.destroy()
        ttk.Label(self.fields_frame,
                  text="No lookup preview yet.\nSelect a product or paste UPCs, then click Look up.",
                  wraplength=460).pack(anchor="w")

    def _set_status(self, message: str, error: bool = False, ok: bool = False):
        self.status_var.set(str(message or ""))
        try:
            self.status_label.configure(foreground=("#b3261e" if error else ("#1a7f37" if ok else "")))
        except tk.TclError:
            pass

    # -- Lookup ------------------------------------------------------------
    def _local_row(self, label: str, upc: str) -> dict | None:
        try:
            if label == self.app.label:
                db = self.app.db
                close = False
            else:
                if self.live_mode or not self.app.registry.exists(label):
                    return None
                db = self.app.registry.open(label)
                close = True
        except Exception:
            return None
        try:
            for cand in _upc_candidates(upc):
                row = db.get(cand)
                if row:
                    return dict(row)
            return None
        except Exception:
            return None
        finally:
            if close:
                try:
                    db.close()
                except Exception:
                    pass

    def _fallback_lookup(self, upcs: list[str], target_label: str):
        translator = load_translator_module(self.app)
        path = local_sim_db_path(translator)
        raw_map = translator.lookup_copos_items(path, upcs)
        reverse: dict = {}
        try:
            reverse = translator.MappingConfig().reverse_categories()
        except Exception:
            reverse = {}
        categories = []
        try:
            categories = list(self.app.category_reg.list_categories())
        except Exception:
            categories = []
        fields = copos_lookup_fields()
        items = []
        counts = {"requested": len(upcs), "matched": 0, "not_in_inventory": 0,
                  "not_in_copos": 0, "missing": 0}
        for upc in upcs:
            entry = raw_map.get(upc) or {}
            row = self._local_row(target_label, upc)
            item = build_lookup_item(upc, target_label, slugify(target_label), row, entry,
                                     categories=categories, reverse_categories=reverse,
                                     fields_meta=fields)
            counts[item["status"]] = counts.get(item["status"], 0) + 1
            items.append(item)
        return items, fields, counts, f"Local copos-sim.db copy (read-only fallback): {path}"

    def _query(self, upcs: list[str], target_label: str):
        local_only = bool(self.local_only_var.get())
        cloud_err = None
        if not local_only:
            try:
                client = getattr(self.app, "workflow_client", None)
                if client is None:
                    raise RuntimeError("Workflow client is unavailable.")
                data = client.copos_lookup(upcs=upcs, db=slugify(target_label))
                rows = data.get("items") or []
                fields = data.get("fields") or copos_lookup_fields()
                counts = data.get("counts") or {
                    "requested": len(upcs),
                    "matched": sum(1 for x in rows if x.get("status") == "matched"),
                    "not_in_inventory": sum(1 for x in rows if x.get("status") == "not_in_inventory"),
                    "not_in_copos": sum(1 for x in rows if x.get("status") == "not_in_copos"),
                    "missing": sum(1 for x in rows if x.get("status") == "missing"),
                }
                return rows, fields, counts, "CoPOS cloud database (copos-tracker-db)"
            except Exception as exc:
                cloud_err = exc
        try:
            rows, fields, counts, source = self._fallback_lookup(upcs, target_label)
            if cloud_err is not None and not local_only:
                source += f" — cloud lookup failed: {str(cloud_err)[:120]}"
            return rows, fields, counts, source
        except Exception as exc:
            if cloud_err is not None:
                raise RuntimeError(f"Cloud lookup failed ({cloud_err}); local copos-sim fallback failed ({exc}).") from exc
            raise

    def _prepare_rows(self, rows: list[dict], fields: list[dict], target_label: str):
        prepared = []
        for raw in rows:
            item = dict(raw)
            item["applied"] = False
            item["target_label"] = self._label_for_slug(item.get("db_slug") or slugify(target_label))
            if item["target_label"] not in self.labels:
                item["target_label"] = target_label
            item["db_slug"] = slugify(item["target_label"])
            prepared.append(item)
        return prepared, [default_decisions(it, fields, self.can_edit_meta) for it in prepared]

    def _label_for_slug(self, slug: str) -> str:
        for lbl in self.labels:
            if slugify(lbl) == slug:
                return lbl
        return self.default_label

    def lookup(self):
        self._sync_vars_to_decisions()
        upcs = parse_upc_list(self.upc_text.get("1.0", "end"))
        if not upcs:
            self._set_status("Enter at least one UPC / EAN.", error=True)
            return []
        if len(upcs) > 200:
            self._set_status("Too many UPCs — limit is 200 per lookup.", error=True)
            return []
        target_label = self.target_var.get() or self.default_label
        self._set_status("Looking up CoPOS items…")
        self.lookup_btn.configure(state="disabled")
        self.update_idletasks()
        try:
            rows, fields, counts, source = self._query(upcs, target_label)
        except Exception as exc:
            self._set_status(str(exc), error=True)
            self.lookup_btn.configure(state="normal")
            return []
        finally:
            try:
                self.lookup_btn.configure(state="normal")
            except tk.TclError:
                pass
        self.fields_meta = list(fields or copos_lookup_fields())
        self.items, self.decisions = self._prepare_rows(rows, self.fields_meta, target_label)
        self.current_index = None
        self._source = source
        self.source_var.set(source)
        self._render_items(select_index=0 if self.items else None)
        status = (
            f"Looked up {counts.get('requested', len(self.items))} UPC(s): "
            f"{counts.get('matched', 0)} matched, "
            f"{counts.get('not_in_inventory', 0)} not in target DB, "
            f"{counts.get('not_in_copos', 0)} not in CoPOS"
        )
        missing = int(counts.get("missing", 0) or 0)
        if missing:
            status += f", {missing} missing (not found in target DB or CoPOS)"
        self._set_status(status + ".", ok=bool(counts.get("matched")))
        return self.items

    # -- Items + fields ----------------------------------------------------
    def _render_items(self, select_index: int | None = None):
        if select_index is None:
            select_index = self.current_index
        for iid in self.items_tree.get_children():
            self.items_tree.delete(iid)
        for idx, item in enumerate(self.items):
            label = "Applied" if item.get("applied") else {
                "matched": "Matched", "not_in_inventory": "Not in DB",
                "not_in_copos": "No CoPOS", "missing": "Missing",
            }.get(item.get("status"), str(item.get("status") or ""))
            product = (item.get("local") or {}).get("title") or (item.get("copos") or {}).get("description") or ""
            self.items_tree.insert("", "end", iid=str(idx),
                                   values=(item.get("upc") or item.get("input_upc") or "",
                                           label, item.get("target_label") or "", product))
        if self.items and select_index is not None and 0 <= select_index < len(self.items):
            iid = str(select_index)
            self.items_tree.selection_set(iid)
            self.items_tree.focus(iid)
            self._on_item_select()
        else:
            self.current_index = None
            self._render_empty_fields()
            self.apply_current_btn.configure(state="disabled")
            self._update_apply_all()

    def _on_item_select(self, _event=None):
        sel = self.items_tree.selection()
        if not sel:
            return
        new_index = int(sel[0])
        if self.current_index is not None and self.current_index != new_index:
            self._sync_vars_to_decisions()
        self.current_index = new_index
        self._load_item_controls()

    def _load_item_controls(self):
        idx = self.current_index
        if idx is None or idx >= len(self.items):
            return
        item = self.items[idx]
        self.item_target_var.set(item.get("target_label") or self.default_label)
        applied = bool(item.get("applied"))
        self.item_target_combo.configure(state="disabled" if (applied or self.live_mode) else "readonly")
        warnings = item.get("warnings") or []
        note_bits = []
        if item.get("local") is None:
            note_bits.append("Not in target database — add it with a scan first.")
        if item.get("match_method") == "alt_code":
            note_bits.append("Matched via CoPOS alternate code.")
        if item.get("match_method") == "plu_suffix":
            plu_code = ((item.get("copos") or {}).get("item_code") or "").strip()
            note_bits.append(
                f"Matched via PLU cross-check (CoPOS PLU {plu_code})."
                if plu_code else "Matched via PLU cross-check."
            )
        if item.get("match_count", 0) > 1:
            note_bits.append("Multiple CoPOS rows matched; showing first.")
        if warnings:
            note_bits.extend(warnings)
        self.item_note_var.set(" ".join(note_bits))
        self._render_fields(idx)
        self.apply_current_btn.configure(
            state="normal" if (item.get("local") and not applied) else "disabled")
        self._update_apply_all()

    def _render_fields(self, idx: int):
        self._loading_fields = True
        for child in self.fields_frame.winfo_children():
            child.destroy()
        self._field_widgets = {}
        item = self.items[idx]
        applied = bool(item.get("applied"))
        header = [("Field", 90), ("Current", 170), ("CoPOS", 170), ("Include", 60), ("Mode", 150)]
        for col, (text, _w) in enumerate(header):
            ttk.Label(self.fields_frame, text=text, font=("TkDefaultFont", 10, "bold")).grid(
                row=0, column=col, sticky="w", padx=3, pady=(0, 3))
        self.fields_frame.columnconfigure(1, weight=1)
        self.fields_frame.columnconfigure(2, weight=1)
        decs = self.decisions[idx]
        for row, fdef in enumerate(self.fields_meta, start=1):
            key = fdef["key"]
            cand = (item.get("candidates") or {}).get(key) or {}
            dec = decs.get(key) or {"checked": False, "mode": "keep"}
            allowed = (self.can_edit_meta or key == "qty_on_hand") and bool(cand.get("has_copos")) and not applied
            current_text = _fmt_value(key, cand.get("current"))
            if cand.get("has_copos"):
                copos_text = _fmt_value(key, cand.get("copos"))
            elif key == "category" and item.get("category_unmapped"):
                copos_text = f"(unmapped code {item.get('copos_category_code') or '?'})"
            else:
                copos_text = "—"
            checked_var = tk.BooleanVar(value=bool(dec.get("checked")) and allowed)
            cb = ttk.Checkbutton(self.fields_frame, variable=checked_var)
            cb.grid(row=row, column=3, sticky="w", padx=3, pady=2)
            ttk.Label(self.fields_frame, text=fdef["label"], font=("TkDefaultFont", 10, "bold")).grid(
                row=row, column=0, sticky="w", padx=3, pady=2)
            ttk.Label(self.fields_frame, text=current_text, wraplength=128).grid(
                row=row, column=1, sticky="w", padx=3, pady=2)
            ttk.Label(self.fields_frame, text=copos_text, wraplength=128).grid(
                row=row, column=2, sticky="w", padx=3, pady=2)
            mode_var = tk.StringVar(value=MODE_LABELS.get(dec.get("mode") or "keep", "Keep"))
            mode_cb = ttk.Combobox(self.fields_frame, textvariable=mode_var,
                                   values=list(MODE_LABELS.values()), state="readonly", width=10)
            mode_cb.grid(row=row, column=4, sticky="w", padx=3, pady=2)
            if (not allowed) or (not dec.get("checked")):
                try:
                    cb.configure(state="disabled")
                except tk.TclError:
                    pass
            if (not allowed) or (not dec.get("checked")):
                try:
                    mode_cb.configure(state="disabled")
                except tk.TclError:
                    pass
            if applied or not allowed:
                try:
                    cb.configure(state="disabled")
                    mode_cb.configure(state="disabled")
                except tk.TclError:
                    pass
            self._field_widgets[key] = {
                "checked_var": checked_var, "mode_var": mode_var,
                "check_widget": cb, "mode_widget": mode_cb,
                "allowed": allowed, "field_def": fdef,
            }
            cb.configure(command=lambda k=key, i=idx: self._on_field_check(k, i))
            mode_cb.bind("<<ComboboxSelected>>", lambda _e, k=key, i=idx: self._on_field_mode(k, i))
        self._loading_fields = False

    def _on_field_check(self, key: str, idx: int):
        if self._loading_fields or idx >= len(self.decisions):
            return
        w = self._field_widgets.get(key) or {}
        checked = bool(w["checked_var"].get())
        self.decisions[idx][key]["checked"] = checked
        try:
            w["mode_widget"].configure(state="readonly" if (checked and w.get("allowed")) else "disabled")
        except tk.TclError:
            pass
        self._update_apply_all()

    def _on_field_mode(self, key: str, idx: int):
        if self._loading_fields or idx >= len(self.decisions):
            return
        w = self._field_widgets.get(key) or {}
        mode = MODE_KEYS.get(w["mode_var"].get(), "keep")
        self.decisions[idx][key]["mode"] = mode
        if mode != "keep" and not w["checked_var"].get():
            w["checked_var"].set(True)
            self.decisions[idx][key]["checked"] = True
            try:
                w["check_widget"].configure(state="normal" if w.get("allowed") else "disabled")
            except tk.TclError:
                pass
        self._update_apply_all()

    def _sync_vars_to_decisions(self, idx: int | None = None):
        if idx is None:
            idx = self.current_index
        if idx is None or idx >= len(self.decisions) or not self._field_widgets:
            return
        for key, w in self._field_widgets.items():
            if key in self.decisions[idx]:
                self.decisions[idx][key]["checked"] = bool(w["checked_var"].get())
                self.decisions[idx][key]["mode"] = MODE_KEYS.get(w["mode_var"].get(), "keep")

    def _on_item_target_change(self, _event=None):
        if self.current_index is None or self.live_mode:
            return
        idx = self.current_index
        label = self.item_target_var.get() or self.default_label
        item = self.items[idx]
        if label == item.get("target_label"):
            return
        self._sync_vars_to_decisions(idx)
        upc = item.get("input_upc") or item.get("upc")
        self._set_status(f"Re-looking up {upc} in {label}…")
        try:
            rows, fields, _counts, source = self._query([upc], label)
        except Exception as exc:
            self._set_status(str(exc), error=True)
            self.item_target_var.set(item.get("target_label") or self.default_label)
            return
        if not rows:
            self._set_status("No lookup result returned.", error=True)
            return
        fields_meta = list(fields or self.fields_meta or copos_lookup_fields())
        prepared, decs = self._prepare_rows(rows[:1], fields_meta, label)
        prepared[0]["target_label"] = label
        prepared[0]["db_slug"] = slugify(label)
        self.items[idx] = prepared[0]
        self.decisions[idx] = decs[0]
        self.source_var.set(source)
        self._render_items(select_index=idx)
        self._set_status(f"{prepared[0].get('upc')}: {prepared[0].get('status')} in {label}.")

    def _ready_indices(self) -> list[int]:
        ready = []
        for idx, item in enumerate(self.items):
            if item.get("applied") or not item.get("local"):
                continue
            plan = copos_apply_plan(item, self.decisions[idx])
            if plan.get("ok"):
                ready.append(idx)
        return ready

    def _update_apply_all(self):
        ready = self._ready_indices()
        try:
            self.apply_all_btn.configure(state="normal" if ready else "disabled",
                                         text=f"Apply all ready ({len(ready)})" if ready else "Apply all ready")
        except tk.TclError:
            pass

    # -- Apply -------------------------------------------------------------
    def apply_current(self):
        self._sync_vars_to_decisions()
        if self.current_index is None:
            return False
        return self.apply_item(self.current_index)

    def apply_item(self, idx: int, silent: bool = False) -> bool:
        if idx < 0 or idx >= len(self.items):
            return False
        item = self.items[idx]
        if item.get("applied"):
            return False
        plan = copos_apply_plan(item, self.decisions[idx])
        if not plan.get("ok"):
            if not silent:
                self._set_status(f"{item.get('upc')}: {plan.get('error')}", error=True)
            return False
        label = item.get("target_label") or self.default_label
        if not self.app._workflow_write_ok("populate from CoPOS", label):
            if not silent:
                self._set_status(f"Your workflow role cannot write to '{label}'.", error=True)
            return False
        fields = plan["fields"]
        if not self.can_edit_meta and any(k not in ("quantity_on_hand", "shelf_stock", "back_stock") for k in fields):
            self._set_status("Staff role can only amend quantities from CoPOS.", error=True)
            return False
        upc = item["upc"]
        try:
            if (not self.live_mode) and label != self.app.label:
                db = self.app.registry.open(label)
                try:
                    if "category" in fields and fields["category"] not in self.app.category_reg.list_categories():
                        raise ValueError("Choose a category from the preset list.")
                    row = db.update_fields(upc, fields, base_fields=plan["base_fields"])
                finally:
                    try:
                        db.close()
                    except Exception:
                        pass
                if row is None:
                    raise RuntimeError("This product is no longer in the database.")
                if any(k in fields for k in ("quantity_on_hand", "shelf_stock", "back_stock")):
                    mirror_fn = getattr(self.app, "_reconcile_spoilage_stock", None)
                    if callable(mirror_fn):
                        mirror_fn(upc, row.get("shelf_stock", 0),
                                  row.get("back_stock", 0),
                                  row.get("quantity_on_hand", 0),
                                  create=False, source_db=label)
                self.app._log(f"Populated product {upc} in {label} from CoPOS: {', '.join(fields)}")
            else:
                ok, res = self.app._save_product(upc, fields, base_fields=plan["base_fields"])
                if not ok:
                    raise RuntimeError(str(res))
        except Exception as exc:
            if not silent:
                self._set_status(f"{upc}: {exc}", error=True)
            return False
        item["applied"] = True
        item["applied_fields"] = list(fields)
        if not silent:
            self._render_items(select_index=idx)
            self._set_status(f"{upc}: updated {', '.join(fields)} — undo and activity log recorded.", ok=True)
        return True

    def apply_all_ready(self):
        self._sync_vars_to_decisions()
        ready = self._ready_indices()
        if not ready:
            self._set_status("No checked fields would change on any product.", error=True)
            return 0
        applied = 0
        errors = []
        for idx in ready:
            if self.apply_item(idx, silent=True):
                applied += 1
            else:
                errors.append(self.items[idx].get("upc") or str(idx))
        self._render_items(select_index=self.current_index if self.current_index in ready else (ready[0] if ready else None))
        if errors:
            self._set_status(f"Applied {applied} of {len(ready)}; failed: {', '.join(errors)} (existing values kept).", error=True)
        else:
            self._set_status(f"Applied {applied} of {len(ready)} product(s) through the normal inventory edit path.", ok=True)
        try:
            self.app.refresh_list()
        except Exception:
            pass
        return applied

    def _close(self):
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


def open_copos_populate_dialog(app):
    old = getattr(app, "_copos_populate_dialog", None)
    if old is not None:
        try:
            if old.winfo_exists():
                old.lift()
                return old
        except tk.TclError:
            pass
    dialog = CoposPopulateDialog(app)
    app._copos_populate_dialog = dialog
    return dialog
