"""PySide6 "Populate from CoPOS…" dialog + pure lookup/apply helpers.

Ported from the upstream Tk module
``barcode-inventory/copos_populate_ui.py`` (same field semantics, apply plan,
defaults, warnings, status messages and per-aisle workflow guards).  The pure
logic helpers are copied/adapted verbatim so their outputs match the upstream
module; no ``tkinter`` code is imported here.

CoPOS item data is read lazily from the local ``copos-sim`` SQLite database
through the unchanged ``copos-bridge/translator.py`` module (located with
:func:`suiteqt.upstream.add_repo`).  The dialog only ever reads the CoPOS
source; writes go through the normal inventory update path (``_save_product``
for the current database, ``registry.open(label).update_fields`` for another
aisle) so undo/history, checks and workflow permissions stay in force.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from suiteqt.theme import PAL
from suiteqt.widgets import button, label

from bridge import idb

# ── Pure lookup constants/helpers (attribution: upstream copos_populate_ui.py) ──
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

ITEM_STATUS_LABELS = {
    "matched": "Matched",
    "not_in_inventory": "Not in DB",
    "not_in_copos": "No CoPOS",
    "missing": "Missing",
}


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
        return {"ok": False, "error": "UPC is not in the target inventory database.",
                "fields": {}, "base_fields": {}, "skipped": []}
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
            fields.update({"quantity_on_hand": new_qty, "shelf_stock": new_shelf,
                           "back_stock": new_back})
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
            if (a is None and value is None) or (
                    a is not None and value is not None and abs(a - value) <= 0.0005):
                skipped.append(key); continue
        elif _clean(current).lower() == _clean(value).lower():
            skipped.append(key); continue
        fields[col] = value
        base_fields[col] = current
    if not fields:
        return {"ok": False, "error": "No checked fields would change.",
                "fields": {}, "base_fields": {}, "skipped": skipped}
    return {"ok": True, "error": "", "fields": fields,
            "base_fields": base_fields, "skipped": skipped}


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
    """Import the sibling ``copos-bridge/translator.py`` lazily (no Tk)."""
    try:
        from suiteqt.upstream import import_from
    except Exception as exc:  # pragma: no cover - environment error path
        raise RuntimeError("suiteqt.upstream is unavailable.") from exc
    override = os.environ.get("COPOS_BRIDGE_DIR") or None
    return import_from("copos_bridge", "translator", override=override)


def local_sim_db_path(translator, app=None, copos_db=None) -> str:
    if copos_db:
        return str(Path(copos_db).expanduser())
    app_path = getattr(app, "copos_db_path", None) if app is not None else None
    if app_path:
        return str(Path(app_path).expanduser())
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
        warnings.append(
            f"CoPOS category code {candidate.get('copos_category_code') or '(blank)'} "
            "is not mapped to a preset inventory category.")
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


class CoposPopulateDialog(QDialog):
    """Preview CoPOS item fields per UPC and apply selected changes."""

    def __init__(self, app, copos_db=None, parent=None):
        super().__init__(parent if parent is not None else app)
        self.app = app
        self.copos_db = copos_db
        self.setWindowTitle("Populate from CoPOS…")
        self.resize(960, 510)
        self.setMinimumSize(860, 460)
        self.setModal(True)

        perm_fn = getattr(app, "_workflow_perm", None)
        self.can_edit_meta = bool(perm_fn("canEditProductMetadata", True)) if callable(perm_fn) else True
        allowed_fn = getattr(app, "_workflow_allowed_labels", None)
        access_fn = getattr(app, "_workflow_access_label", None)
        raw_labels = list(sorted(app.registry.list_labels(), key=str.casefold))
        self.labels = list(allowed_fn(raw_labels)) if callable(allowed_fn) else raw_labels
        app_label = getattr(app, "label", "")
        if app_label and app_label not in self.labels:
            access = access_fn(app_label) if callable(access_fn) else "manage"
            if access != "none":
                self.labels.append(app_label)
        if not self.labels:
            self.labels = [app_label]
        self.default_label = app_label if app_label in self.labels else self.labels[0]
        self.live_mode = bool(getattr(app, "live_mode", False))
        if self.live_mode:
            self.labels = [self.default_label]

        self.items: list[dict] = []
        self.fields_meta: list[dict] = []
        self.decisions: list[dict] = []
        self.current_index: int | None = None
        self._field_widgets: dict[str, dict] = {}
        self._loading_fields = False
        self._rendering_items = False
        self._source = ""

        self._build_ui()
        codes: list[str] = []
        try:
            selected_fn = getattr(app, "selected_codes", None) or getattr(app, "_selected_codes", None)
            if callable(selected_fn):
                codes = list(selected_fn() or [])
        except Exception:
            codes = []
        if codes:
            self.upc_text.setPlainText("\n".join(codes))
            self._set_status(
                f"Selected {len(codes)} product(s) prefilled — click Look up in CoPOS.")
        else:
            self._set_status(
                "Enter one or more UPCs, or select a product first, then click Look up in CoPOS.")

    # -- UI ----------------------------------------------------------------
    def _build_ui(self):
        wrap = QVBoxLayout(self)
        wrap.setContentsMargins(8, 8, 8, 8)
        wrap.setSpacing(6)

        top = QHBoxLayout()
        top.addWidget(label("Target DB:"))
        self.target_combo = QComboBox()
        self.target_combo.addItems(self.labels)
        self.target_combo.setCurrentText(self.default_label)
        self.target_combo.setMinimumWidth(150)
        top.addWidget(self.target_combo)
        self.local_only_check = QCheckBox("Use local copy (read-only fallback)")
        top.addWidget(self.local_only_check)
        top.addStretch(1)
        wrap.addLayout(top)

        wrap.addWidget(label("UPC / EAN list (one per line or comma-separated):"))
        self.upc_text = QPlainTextEdit()
        self.upc_text.setFixedHeight(54)
        self.upc_text.setPlaceholderText("Enter one or more UPCs / EANs…")
        wrap.addWidget(self.upc_text)

        btns = QHBoxLayout()
        self.lookup_btn = button("Look up in CoPOS", lambda: self.lookup(), "primary")
        btns.addWidget(self.lookup_btn)
        self.apply_all_btn = button("Apply all ready", self.apply_all_ready)
        self.apply_all_btn.setEnabled(False)
        btns.addWidget(self.apply_all_btn)
        self.source_label = label("", "muted", wrap=True)
        btns.addWidget(self.source_label, 1)
        wrap.addLayout(btns)

        self.status_label = label("", None, wrap=True)
        wrap.addWidget(self.status_label)

        body = QHBoxLayout()
        body.setSpacing(8)
        wrap.addLayout(body, 1)

        left = QVBoxLayout()
        left.setSpacing(4)
        body.addLayout(left, 0)
        self.items_table = QTableWidget(0, 4)
        self.items_table.setHorizontalHeaderLabels(["UPC", "Status", "Target DB", "Product"])
        self.items_table.verticalHeader().setVisible(False)
        self.items_table.setShowGrid(False)
        self.items_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.items_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.items_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.items_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.items_table.setColumnWidth(0, 112)
        self.items_table.setColumnWidth(1, 74)
        self.items_table.setColumnWidth(2, 80)
        self.items_table.setMinimumWidth(450)
        self.items_table.setMaximumWidth(520)
        self.items_table.itemSelectionChanged.connect(self._on_item_select)
        left.addWidget(self.items_table, 1)

        item_tools = QHBoxLayout()
        item_tools.addWidget(label("Selected item target DB:"))
        self.item_target_combo = QComboBox()
        self.item_target_combo.addItems(self.labels)
        self.item_target_combo.setCurrentText(self.default_label)
        self.item_target_combo.setMinimumWidth(130)
        self.item_target_combo.activated.connect(self._on_item_target_change)
        item_tools.addWidget(self.item_target_combo)
        item_tools.addStretch(1)
        left.addLayout(item_tools)
        self.item_note_label = label("", "muted", wrap=True)
        left.addWidget(self.item_note_label)

        right = QVBoxLayout()
        right.setSpacing(4)
        body.addLayout(right, 1)
        self.fields_empty_label = label(
            "No lookup preview yet.\nSelect a product or paste UPCs, then click Look up.",
            "muted", wrap=True)
        right.addWidget(self.fields_empty_label)
        self.fields_table = QTableWidget(0, 5)
        self.fields_table.setHorizontalHeaderLabels(
            ["Field", "Current", "CoPOS", "Include", "Mode"])
        self.fields_table.verticalHeader().setVisible(False)
        self.fields_table.setShowGrid(False)
        self.fields_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.fields_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.fields_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.fields_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.fields_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.fields_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.fields_table.setColumnWidth(0, 90)
        self.fields_table.setColumnWidth(3, 60)
        self.fields_table.setColumnWidth(4, 120)
        self.fields_table.hide()
        right.addWidget(self.fields_table, 1)

        footer = QHBoxLayout()
        self.apply_current_btn = button("Apply selected item", self.apply_current)
        self.apply_current_btn.setEnabled(False)
        footer.addWidget(self.apply_current_btn)
        footer.addWidget(label(
            "Normal inventory update path (undo, activity log, conflict checks).", "muted"))
        footer.addStretch(1)
        self.close_btn = button("Close", self._close)
        footer.addWidget(self.close_btn)
        wrap.addLayout(footer)

    def _render_empty_fields(self):
        self._loading_fields = True
        self._field_widgets = {}
        self.fields_table.clearContents()
        self.fields_table.setRowCount(0)
        self.fields_table.hide()
        self.fields_empty_label.setText(
            "No lookup preview yet.\nSelect a product or paste UPCs, then click Look up.")
        self.fields_empty_label.show()
        self._loading_fields = False

    def _set_status(self, message: str, error: bool = False, ok: bool = False):
        self.status_label.setText(str(message or ""))
        color = "#b3261e" if error else ("#1a7f37" if ok else "")
        self.status_label.setStyleSheet(f"color: {color};" if color else "")

    # -- Lookup ------------------------------------------------------------
    def _local_row(self, label_name: str, upc: str) -> dict | None:
        try:
            if label_name == self.app.label:
                db = self.app.db
                close = False
            else:
                if self.live_mode or not self.app.registry.exists(label_name):
                    return None
                db = self.app.registry.open(label_name)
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
        path = local_sim_db_path(translator, self.app, self.copos_db)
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
            item = build_lookup_item(
                upc, target_label, idb.slugify(target_label), row, entry,
                categories=categories, reverse_categories=reverse,
                fields_meta=fields)
            counts[item["status"]] = counts.get(item["status"], 0) + 1
            items.append(item)
        return items, fields, counts, f"Local copos-sim.db copy (read-only fallback): {path}"

    def _query(self, upcs: list[str], target_label: str):
        local_only = bool(self.local_only_check.isChecked())
        cloud_err = None
        if not local_only:
            try:
                client = getattr(self.app, "workflow_client", None)
                if client is None:
                    raise RuntimeError("Workflow client is unavailable.")
                data = client.copos_lookup(upcs=upcs, db=idb.slugify(target_label))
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
                raise RuntimeError(
                    f"Cloud lookup failed ({cloud_err}); local copos-sim fallback failed ({exc})."
                ) from exc
            raise

    def _prepare_rows(self, rows: list[dict], fields: list[dict], target_label: str):
        prepared = []
        for raw in rows:
            item = dict(raw)
            item["applied"] = False
            item["target_label"] = self._label_for_slug(
                item.get("db_slug") or idb.slugify(target_label))
            if item["target_label"] not in self.labels:
                item["target_label"] = target_label
            item["db_slug"] = idb.slugify(item["target_label"])
            prepared.append(item)
        return prepared, [default_decisions(it, fields, self.can_edit_meta) for it in prepared]

    def _label_for_slug(self, slug: str) -> str:
        for lbl in self.labels:
            if idb.slugify(lbl) == slug:
                return lbl
        return self.default_label

    def lookup(self, query_text=None, target_label=None):
        self._sync_vars_to_decisions()
        # A QPushButton.clicked signal passes checked=False; never treat that
        # boolean as the UPC list (it would overwrite the typed/pasted UPCs and
        # look up the literal string "False").
        if query_text is None or isinstance(query_text, bool):
            text = self.upc_text.toPlainText()
        else:
            text = str(query_text)
            self.upc_text.setPlainText(text)
        upcs = parse_upc_list(text)
        if not upcs:
            self._set_status("Enter at least one UPC / EAN.", error=True)
            return []
        if len(upcs) > 200:
            self._set_status("Too many UPCs — limit is 200 per lookup.", error=True)
            return []
        if target_label:
            if target_label in self.labels:
                self.target_combo.setCurrentText(target_label)
            label_name = target_label
        else:
            label_name = self.target_combo.currentText() or self.default_label
        self._set_status("Looking up CoPOS items…")
        self.lookup_btn.setEnabled(False)
        try:
            rows, fields, counts, source = self._query(upcs, label_name)
        except Exception as exc:
            self._set_status(str(exc), error=True)
            return []
        finally:
            try:
                self.lookup_btn.setEnabled(True)
            except RuntimeError:
                pass
        self.fields_meta = list(fields or copos_lookup_fields())
        self.items, self.decisions = self._prepare_rows(rows, self.fields_meta, label_name)
        self.current_index = None
        self._source = source
        self.source_label.setText(source)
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
    def _item_display_label(self, item: dict) -> str:
        if item.get("applied"):
            return "Applied"
        return ITEM_STATUS_LABELS.get(item.get("status"), str(item.get("status") or ""))

    def _render_items(self, select_index: int | None = None):
        if select_index is None:
            select_index = self.current_index
        self._rendering_items = True
        self.items_table.blockSignals(True)
        self.items_table.clearContents()
        self.items_table.setRowCount(len(self.items))
        for idx, item in enumerate(self.items):
            product = ((item.get("local") or {}).get("title")
                       or (item.get("copos") or {}).get("description") or "")
            values = (
                item.get("upc") or item.get("input_upc") or "",
                self._item_display_label(item),
                item.get("target_label") or "",
                product,
            )
            for col, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                self.items_table.setItem(idx, col, cell)
        if self.items and select_index is not None and 0 <= select_index < len(self.items):
            self.items_table.selectRow(select_index)
            self.current_index = select_index
            self.items_table.blockSignals(False)
            self._rendering_items = False
            self._load_item_controls()
        else:
            self.current_index = None
            self.items_table.clearSelection()
            self.items_table.blockSignals(False)
            self._rendering_items = False
            self._render_empty_fields()
            self.apply_current_btn.setEnabled(False)
            self._update_apply_all()

    def _on_item_select(self):
        if self._rendering_items or self._loading_fields:
            return
        rows = self.items_table.selectionModel().selectedRows()
        if not rows:
            return
        new_index = rows[0].row()
        if new_index < 0 or new_index >= len(self.items):
            return
        if self.current_index is not None and self.current_index != new_index:
            self._sync_vars_to_decisions()
        self.current_index = new_index
        self._load_item_controls()

    def select_item(self, idx: int) -> bool:
        if idx is None or idx < 0 or idx >= len(self.items):
            return False
        if self.current_index is not None and self.current_index != idx:
            self._sync_vars_to_decisions()
        self.current_index = idx
        self._rendering_items = True
        self.items_table.blockSignals(True)
        self.items_table.selectRow(idx)
        self.items_table.blockSignals(False)
        self._rendering_items = False
        self._load_item_controls()
        return True

    def _load_item_controls(self):
        idx = self.current_index
        if idx is None or idx >= len(self.items):
            return
        item = self.items[idx]
        self.item_target_combo.setCurrentText(item.get("target_label") or self.default_label)
        applied = bool(item.get("applied"))
        self.item_target_combo.setEnabled(not (applied or self.live_mode))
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
        self.item_note_label.setText(" ".join(note_bits))
        self._render_fields(idx)
        self.apply_current_btn.setEnabled(bool(item.get("local") and not applied))
        self._update_apply_all()

    def _render_fields(self, idx: int):
        self._loading_fields = True
        self._field_widgets = {}
        item = self.items[idx]
        applied = bool(item.get("applied"))
        self.fields_empty_label.hide()
        self.fields_table.show()
        self.fields_table.clearContents()
        self.fields_table.setRowCount(len(self.fields_meta))
        decs = self.decisions[idx]
        for row, fdef in enumerate(self.fields_meta):
            key = fdef["key"]
            cand = (item.get("candidates") or {}).get(key) or {}
            dec = decs.get(key) or {"checked": False, "mode": "keep"}
            allowed = ((self.can_edit_meta or key == "qty_on_hand")
                       and bool(cand.get("has_copos")) and not applied)
            current_text = _fmt_value(key, cand.get("current"))
            if cand.get("has_copos"):
                copos_text = _fmt_value(key, cand.get("copos"))
            elif key == "category" and item.get("category_unmapped"):
                copos_text = f"(unmapped code {item.get('copos_category_code') or '?'})"
            else:
                copos_text = "—"
            field_item = QTableWidgetItem(str(fdef["label"]))
            current_item = QTableWidgetItem(str(current_text))
            copos_item = QTableWidgetItem(str(copos_text))
            self.fields_table.setItem(row, 0, field_item)
            self.fields_table.setItem(row, 1, current_item)
            self.fields_table.setItem(row, 2, copos_item)

            checked = bool(dec.get("checked")) and allowed
            cb = QCheckBox()
            cb.setChecked(checked)
            enable_controls = bool(allowed and checked and not applied)
            cb.setEnabled(enable_controls)
            cb.toggled.connect(lambda _state, k=key, i=idx: self._on_field_check(k, i))
            self.fields_table.setCellWidget(row, 3, cb)

            mode_cb = QComboBox()
            mode_cb.addItems(list(MODE_LABELS.values()))
            mode_cb.setCurrentText(MODE_LABELS.get(dec.get("mode") or "keep", "Keep"))
            mode_cb.setEnabled(enable_controls)
            mode_cb.currentTextChanged.connect(
                lambda text, k=key, i=idx: self._on_field_mode(k, i, text))
            self.fields_table.setCellWidget(row, 4, mode_cb)

            self._field_widgets[key] = {
                "checkbox": cb, "mode_combo": mode_cb,
                "allowed": allowed, "field_def": fdef,
            }
        self._loading_fields = False

    def _on_field_check(self, key: str, idx: int):
        if self._loading_fields or idx >= len(self.decisions):
            return
        w = self._field_widgets.get(key) or {}
        if not w:
            return
        dec = self.decisions[idx].get(key)
        if dec is None:
            return
        checked = bool(w["checkbox"].isChecked())
        if checked and not w.get("allowed"):
            w["checkbox"].blockSignals(True)
            w["checkbox"].setChecked(False)
            w["checkbox"].blockSignals(False)
            return
        dec["checked"] = checked
        try:
            w["mode_combo"].setEnabled(bool(checked and w.get("allowed")))
        except RuntimeError:
            pass
        self._update_apply_all()

    def _on_field_mode(self, key: str, idx: int, text: str | None = None):
        if self._loading_fields or idx >= len(self.decisions):
            return
        w = self._field_widgets.get(key) or {}
        if not w:
            return
        dec = self.decisions[idx].get(key)
        if dec is None:
            return
        if text is None:
            text = w["mode_combo"].currentText()
        mode = MODE_KEYS.get(text, "keep")
        if mode != "keep" and not w.get("allowed"):
            self._loading_fields = True
            w["mode_combo"].setCurrentText(MODE_LABELS.get(dec.get("mode") or "keep", "Keep"))
            self._loading_fields = False
            return
        dec["mode"] = mode
        if mode != "keep" and not w["checkbox"].isChecked():
            w["checkbox"].blockSignals(True)
            w["checkbox"].setChecked(True)
            w["checkbox"].blockSignals(False)
            dec["checked"] = True
            try:
                w["checkbox"].setEnabled(bool(w.get("allowed")))
            except RuntimeError:
                pass
        self._update_apply_all()

    def set_decision(self, field: str, checked=None, mode=None, idx: int | None = None) -> bool:
        """Programmatically update one field decision (used by tests/automation)."""
        if idx is None:
            idx = self.current_index
        if idx is None or idx < 0 or idx >= len(self.items):
            return False
        decs = self.decisions[idx]
        if field not in decs:
            return False
        item = self.items[idx]
        cand = (item.get("candidates") or {}).get(field) or {}
        allowed = ((self.can_edit_meta or field == "qty_on_hand")
                   and bool(cand.get("has_copos")) and not item.get("applied"))
        dec = decs[field]
        if mode is not None:
            mode_key = MODE_KEYS.get(mode, mode)
            if mode_key not in MODE_LABELS:
                return False
            if mode_key != "keep" and not allowed:
                return False
            dec["mode"] = mode_key
            if mode_key != "keep" and checked is None:
                checked = True
        if checked is not None:
            want = bool(checked)
            if want and not allowed:
                return False
            dec["checked"] = want
        if self.current_index == idx and self._field_widgets.get(field):
            w = self._field_widgets[field]
            self._loading_fields = True
            w["checkbox"].setChecked(bool(dec.get("checked")))
            w["mode_combo"].setCurrentText(MODE_LABELS.get(dec.get("mode") or "keep", "Keep"))
            self._loading_fields = False
            enabled = bool(allowed and dec.get("checked") and not item.get("applied"))
            w["checkbox"].setEnabled(enabled)
            w["mode_combo"].setEnabled(enabled)
        self._update_apply_all()
        return True

    def _sync_vars_to_decisions(self, idx: int | None = None):
        if idx is None:
            idx = self.current_index
        if idx is None or idx >= len(self.decisions) or not self._field_widgets:
            return
        for key, w in self._field_widgets.items():
            if key in self.decisions[idx]:
                self.decisions[idx][key]["checked"] = bool(w["checkbox"].isChecked())
                self.decisions[idx][key]["mode"] = MODE_KEYS.get(
                    w["mode_combo"].currentText(), "keep")

    def _on_item_target_change(self, _index=None):
        if self.current_index is None or self.live_mode:
            return
        idx = self.current_index
        label_name = self.item_target_combo.currentText() or self.default_label
        item = self.items[idx]
        if label_name == item.get("target_label"):
            return
        self.set_item_target(label_name)

    def set_item_target(self, label_name: str, idx: int | None = None) -> bool:
        if idx is None:
            idx = self.current_index
        if idx is None or idx < 0 or idx >= len(self.items) or self.live_mode:
            return False
        item = self.items[idx]
        if label_name == item.get("target_label"):
            return True
        self._sync_vars_to_decisions(idx)
        upc = item.get("input_upc") or item.get("upc")
        self._set_status(f"Re-looking up {upc} in {label_name}…")
        try:
            rows, fields, _counts, source = self._query([upc], label_name)
        except Exception as exc:
            self._set_status(str(exc), error=True)
            self.item_target_combo.setCurrentText(
                item.get("target_label") or self.default_label)
            return False
        if not rows:
            self._set_status("No lookup result returned.", error=True)
            return False
        fields_meta = list(fields or self.fields_meta or copos_lookup_fields())
        prepared, decs = self._prepare_rows(rows[:1], fields_meta, label_name)
        prepared[0]["target_label"] = label_name
        prepared[0]["db_slug"] = idb.slugify(label_name)
        self.items[idx] = prepared[0]
        self.decisions[idx] = decs[0]
        self.fields_meta = fields_meta
        self.source_label.setText(source)
        self._render_items(select_index=idx)
        self._set_status(f"{prepared[0].get('upc')}: {prepared[0].get('status')} in {label_name}.")
        return True

    def _ready_indices(self) -> list[int]:
        ready = []
        for idx, item in enumerate(self.items):
            if item.get("applied") or not item.get("local"):
                continue
            plan = copos_apply_plan(item, self.decisions[idx])
            if plan.get("ok"):
                ready.append(idx)
        return ready

    def ready_indices(self) -> list[int]:
        return self._ready_indices()

    def _update_apply_all(self):
        ready = self._ready_indices()
        try:
            self.apply_all_btn.setEnabled(bool(ready))
            self.apply_all_btn.setText(
                f"Apply all ready ({len(ready)})" if ready else "Apply all ready")
        except RuntimeError:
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
        label_name = item.get("target_label") or self.default_label
        write_ok_fn = getattr(self.app, "_workflow_write_ok", None)
        if callable(write_ok_fn) and not write_ok_fn("populate from CoPOS", label_name):
            if not silent:
                self._set_status(f"Your workflow role cannot write to '{label_name}'.",
                                 error=True)
            return False
        fields = plan["fields"]
        if not self.can_edit_meta and any(
                k not in ("quantity_on_hand", "shelf_stock", "back_stock") for k in fields):
            self._set_status("Staff role can only amend quantities from CoPOS.", error=True)
            return False
        upc = item["upc"]
        try:
            if (not self.live_mode) and label_name != getattr(self.app, "label", None):
                db = self.app.registry.open(label_name)
                try:
                    if ("category" in fields
                            and fields["category"] not in self.app.category_reg.list_categories()):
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
                        mirror_fn(upc, row.get("shelf_stock"),
                                  row.get("back_stock"), row.get("quantity_on_hand"),
                                  create=False, source_db=label_name)
                log_fn = getattr(self.app, "_log", None)
                if callable(log_fn):
                    log_fn(f"Populated product {upc} in {label_name} from CoPOS: "
                           f"{', '.join(fields)}")
            else:
                save_fn = getattr(self.app, "_save_product", None)
                if callable(save_fn):
                    ok, res = save_fn(upc, fields, base_fields=plan["base_fields"])
                    if not ok:
                        raise RuntimeError(str(res))
                else:
                    db_obj = getattr(self.app, "db", None)
                    if db_obj is None:
                        raise RuntimeError("Inventory database is unavailable.")
                    if ("category" in fields
                            and fields["category"] not in self.app.category_reg.list_categories()):
                        raise ValueError("Choose a category from the preset list.")
                    row = db_obj.update_fields(upc, fields, base_fields=plan["base_fields"])
                    if row is None:
                        raise RuntimeError("This product is no longer in the database.")
                    if any(k in fields for k in ("quantity_on_hand", "shelf_stock", "back_stock")):
                        mirror_fn = getattr(self.app, "_reconcile_spoilage_stock", None)
                        if callable(mirror_fn):
                            mirror_fn(upc, row.get("shelf_stock"),
                                      row.get("back_stock"), row.get("quantity_on_hand"),
                                      create=False, source_db=label_name)
                    log_fn = getattr(self.app, "_log", None)
                    if callable(log_fn):
                        log_fn(f"Populated product {upc} in {label_name} from CoPOS: "
                               f"{', '.join(fields)}")
                    refresh_fn = getattr(self.app, "refresh_list", None)
                    if callable(refresh_fn):
                        try:
                            refresh_fn()
                        except Exception:
                            pass
        except Exception as exc:
            if not silent:
                self._set_status(f"{upc}: {exc}", error=True)
            return False
        item["applied"] = True
        item["applied_fields"] = list(fields)
        if not silent:
            self._render_items(select_index=idx)
            self._set_status(
                f"{upc}: updated {', '.join(fields)} — undo and activity log recorded.",
                ok=True)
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
        select_idx = (self.current_index if self.current_index in ready
                      else (ready[0] if ready else None))
        self._render_items(select_index=select_idx)
        if errors:
            self._set_status(
                f"Applied {applied} of {len(ready)}; failed: {', '.join(errors)} "
                "(existing values kept).", error=True)
        else:
            self._set_status(
                f"Applied {applied} of {len(ready)} product(s) through the normal "
                "inventory edit path.", ok=True)
        refresh_fn = getattr(self.app, "refresh_list", None)
        if callable(refresh_fn):
            try:
                refresh_fn()
            except Exception:
                pass
        return applied

    def _close(self):
        self.close()


def open_copos_populate_dialog(app, copos_db=None):
    old = getattr(app, "_copos_populate_dialog", None)
    if old is not None:
        try:
            if old.isVisible():
                old.raise_()
                old.activateWindow()
                return old
        except RuntimeError:
            pass
    dialog = CoposPopulateDialog(app, copos_db=copos_db)
    app._copos_populate_dialog = dialog
    dialog.show()
    return dialog


__all__ = [
    "LOOKUP_FIELDS", "LOOKUP_FIELD_TO_COLUMN", "MODE_LABELS", "MODE_KEYS",
    "ITEM_STATUS_LABELS", "copos_lookup_fields", "parse_upc_list",
    "copos_lookup_candidate", "copos_apply_plan", "default_decisions",
    "load_translator_module", "local_sim_db_path", "build_lookup_item",
    "_clean", "_clean_size", "_price", "_int_qty", "_mapped_category",
    "_upc_candidates", "_fmt_value", "CoposPopulateDialog",
    "open_copos_populate_dialog",
]
