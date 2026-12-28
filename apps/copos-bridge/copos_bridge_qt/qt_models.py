"""QAbstractTableModel column specs + row builders for the CoPOS Bridge port."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView

from suiteqt.models import Column, ListTableModel, configure_table_view
from suiteqt.theme import BADGE_COLORS

STATUS_FG = {
    "new": BADGE_COLORS["ok"][0],
    "matched": BADGE_COLORS["info"][0],
    "conflict": BADGE_COLORS["warn"][0],
    "update": BADGE_COLORS["info"][0],
    "unknown": BADGE_COLORS["warn"][0],
    "unchanged": "#5B6775",
}


def _price(value) -> str:
    if value is None or value == "":
        return ""
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def _status_fg(row: dict, _index: int):
    key = row.get("tag") or row.get("status") or ""
    return STATUS_FG.get(str(key).lower())


# ── category mapping ──────────────────────────────────────────────────
MAPPING_COLUMNS = [
    Column("category", "Local category", width=160),
    Column("code", "CoPOS code (max 8)", width=150),
    Column("department", "Dept #", width=70),
    Column("description", "CoPOS description", width=200),
    Column("random_weight", "Random Wt", width=100),
    Column("vendor", "Vendor override", width=140),
    Column("cost", "Cost override", width=120, align="right",
           display=lambda r: _price(r.get("cost"))),
    Column("price", "Price override", width=120, align="right",
           display=lambda r: _price(r.get("price"))),
]

# ── converted item preview ────────────────────────────────────────────
PREVIEW_COLUMNS = [
    Column("code", "UPC / PLU", width=150),
    Column("description", "Description", width=240),
    Column("department", "Dept", width=55),
    Column("category_code", "Cat", width=60),
    Column("brand_code", "Brand", width=70),
    Column("unit_cost", "Cost", width=65, align="right"),
    Column("unit_srp", "SRP", width=65, align="right"),
    Column("qty_on_hand", "QOH", width=55, align="right"),
    Column("item_units", "Units", width=55),
]

# ── import preview plan ───────────────────────────────────────────────
IMPORT_PLAN_COLUMNS = [
    Column("status", "Status", width=85, foreground=_status_fg),
    Column("code", "UPC / PLU", width=150),
    Column("description", "CoPOS description", width=205),
    Column("our_title", "Our title", width=200),
    Column("their_title", "CoPOS title", width=195),
    Column("our_vendor", "Our vendor", width=105),
    Column("their_vendor", "CoPOS vendor", width=105),
    Column("our_price", "Ours $", width=65, align="right"),
    Column("their_price", "CoPOS $", width=70, align="right"),
    Column("our_cost", "Ours cost $", width=80, align="right"),
    Column("their_cost", "CoPOS cost $", width=85, align="right"),
    Column("our_cat", "Our category", width=115),
    Column("their_cat", "CoPOS category", width=120),
    Column("action", "Planned action", width=260),
]

# ── movement top 10 preview ──────────────────────────────────────────
MOVEMENT_TOP_COLUMNS = [
    Column("rank", "#", width=40, align="right"),
    Column("code", "UPC / Item", width=135),
    Column("description", "Description", width=260),
    Column("units", "Units / 6-mo", width=100, align="right",
           display=lambda r: f"{float(r.get('units') or 0):g}"),
    Column("secondary", "On sale / 3-mo", width=110, align="right",
           display=lambda r: f"{float(r.get('secondary') or 0):g}"),
    Column("tertiary", "Spoiled / 30-d", width=110, align="right",
           display=lambda r: f"{float(r.get('tertiary') or 0):g}"),
    Column("amount", "Sales $ / SRP", width=105, align="right",
           display=lambda r: _price(r.get("amount"))),
    Column("status", "Match", width=95, foreground=_status_fg),
    Column("db", "Local DB", width=120),
    Column("stock", "Stock after", width=90, align="right"),
]


def movement_top_rows(rows: list[dict]) -> list[dict]:
    """Normalize daily-movement or legacy movement top rows for the table."""
    out = []
    for index, raw in enumerate(rows or [], 1):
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
        if r.get("stock") is not None and str(r.get("stock")).strip() != "":
            try:
                r["stock"] = int(r["stock"])
            except (TypeError, ValueError):
                pass
        out.append(r)
    return out


# ── amend preview plan ────────────────────────────────────────────────
AMEND_PLAN_COLUMNS = [
    Column("status", "Status", width=95, foreground=_status_fg),
    Column("source_code", "Source code", width=125),
    Column("target", "CoPOS code", width=125),
    Column("description", "CoPOS description", width=300),
    Column("changes", "Changes (old → new)", width=520),
]

# ── backup ledger ─────────────────────────────────────────────────────
BACKUP_COLUMNS = [
    Column("id", "Backup id", width=210),
    Column("created", "Created (UTC)", width=150),
    Column("event", "Event", width=80),
    Column("kind", "Kind", width=110),
    Column("target", "Target", width=160),
    Column("files", "Files", width=180),
    Column("summary", "Summary", width=240),
]


def _sort_bridge_rows(rows: list[dict], col: Column,
                      descending: bool = False) -> list[dict]:
    """Stable click-sort: numeric-like values first, text next, blanks last."""
    numeric: list[tuple[float, int, dict]] = []
    text: list[tuple[str, int, dict]] = []
    blank: list[dict] = []
    for order, row in enumerate(rows):
        value = col.sortable_value(row)
        if value is None or (isinstance(value, str) and not value.strip()):
            blank.append(row)
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            numeric.append((float(value), order, row))
            continue
        raw = str(value).strip()
        try:
            numeric.append((float(raw.replace("$", "").replace(",", "")),
                            order, row))
        except ValueError:
            text.append((raw.lower(), order, row))
    numeric.sort(key=lambda item: (item[0], item[1]), reverse=descending)
    text.sort(key=lambda item: (item[0], item[1]), reverse=descending)
    return [row for _, _, row in numeric] + [row for _, _, row in text] + blank


def install_app_table_sorting(view, model: ListTableModel,
                              columns: list[Column]) -> None:
    """Click a column header to sort (asc/desc indicator; selection kept)."""
    view.setSortingEnabled(False)
    header = view.horizontalHeader()
    header.setSectionsClickable(True)
    header.setSortIndicatorShown(True)
    header.setToolTip("Click a column heading to sort ascending/descending")
    state = {"key": None, "descending": False}

    def on_section_clicked(index: int) -> None:
        if not (0 <= index < len(columns)):
            return
        col = columns[index]
        if state["key"] == col.key:
            descending = not state["descending"]
        else:
            descending = False
        selected_key = None
        current = view.currentIndex()
        if current.isValid():
            row = model.row_at(current.row())
            if row is not None:
                selected_key = row.get(model.row_key)
        model.set_rows(_sort_bridge_rows(model.rows, col,
                                         descending=descending))
        header.setSortIndicator(
            index, Qt.SortOrder.DescendingOrder if descending
            else Qt.SortOrder.AscendingOrder)
        state["key"] = col.key
        state["descending"] = descending
        if selected_key is not None:
            restored = model.index_of_key(selected_key)
            if restored >= 0:
                view.selectRow(restored)

    header.sectionClicked.connect(on_section_clicked)


def configure_app_table(view, model: ListTableModel, columns: list[Column],
                        stretch_key: str | None = None) -> None:
    """Standard read-only table setup with status pills/copy/sorting + widths."""
    configure_table_view(view, model, select_rows=True, single=True)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    # all columns keep the same Interactive resize mode (no Stretch column)
    for index, col in enumerate(columns):
        view.setColumnWidth(index, col.width)
    for index, col in enumerate(columns):
        if col.key == "status":
            from suiteqt.widgets import StatusPillDelegate
            view.setItemDelegateForColumn(
                index, StatusPillDelegate(width_hint=max(80, col.width),
                                          parent=view))
    from suiteqt.tableview import install_table_copy
    install_table_copy(view, cell_label="code" if any(
        c.key == "code" for c in columns) else "cell")
    install_app_table_sorting(view, model, columns)


# ── row builders ──────────────────────────────────────────────────────
def mapping_rows(mapping) -> list[dict]:
    rows: list[dict] = []
    for name in sorted((mapping.data.get("categories") or {}).keys()):
        entry = mapping.data["categories"].get(name) or {}
        rows.append({
            "key": name,
            "category": name,
            "code": entry.get("code", "") or "",
            "department": entry.get("department", "") or "",
            "description": entry.get("description", "") or "",
            "random_weight": entry.get("random_weight", "N") or "N",
            "vendor": entry.get("vendor", "") or "",
            "cost": entry.get("cost", ""),
            "price": entry.get("price", ""),
        })
    return rows


def export_preview_rows(built: dict, limit: int = 400) -> list[dict]:
    return [dict(row) for row in (built.get("items") or [])[:limit]]


def import_plan_rows(plan: dict) -> list[dict]:
    rows: list[dict] = []
    for entry in plan.get("entries") or []:
        copos = entry.get("copos") or {}
        local = entry.get("local") or {}
        status = entry["status"]
        if entry.get("conflicts"):
            tag, label = "conflict", "conflict"
        elif status == "matched":
            tag, label = "matched", "matched"
        else:
            tag, label = "new", "new"
        if entry.get("conflicts"):
            action = "update: overwrite option needed for " + ", ".join(
                c["field"] for c in entry["conflicts"])
            if entry.get("fill"):
                action += "; fill " + ",".join(sorted(entry["fill"].keys()))
        elif status == "matched":
            action = (("fill " + ",".join(sorted(entry["fill"].keys())))
                      if entry.get("fill") else "no field changes")
        else:
            action = "create in target database"
        if entry.get("duplicates_copos"):
            action += f"; +{len(entry['duplicates_copos'])} CoPOS duplicate(s)"
        rows.append({
            "key": entry.get("item_code", ""),
            "status": label,
            "tag": tag,
            "code": entry.get("item_code", ""),
            "description": copos.get("description", ""),
            "our_title": local.get("title", ""),
            "their_title": copos.get("description", ""),
            "our_vendor": local.get("vendor", ""),
            "their_vendor": copos.get("vendor_code", ""),
            "our_price": _price(local.get("price")) if local else "",
            "their_price": _price(copos.get("unit_srp")),
            "our_cost": _price(local.get("cost")) if local else "",
            "their_cost": _price(copos.get("unit_cost")),
            "our_cat": local.get("category", ""),
            "their_cat": entry.get("copos_category_display",
                                   copos.get("category_code", "")),
            "action": action,
        })
    return rows


def amend_plan_rows(plan: dict, limit: int = 600) -> list[dict]:
    rows: list[dict] = []
    for index, entry in enumerate((plan.get("entries") or [])[:limit]):
        changes = "; ".join(
            f"{c['field']}: {c['old'] if c['old'] not in (None, '') else '∅'} → {c['new']}"
            for c in entry.get("changes") or [])
        if entry.get("warning") and not changes:
            changes = entry["warning"]
        rows.append({
            "key": f"{entry.get('source_code', '')}-{index}",
            "status": entry["status"],
            "tag": entry["status"],
            "source_code": entry.get("source_code", ""),
            "target": entry.get("target_code") or "",
            "description": entry.get("description") or "",
            "changes": changes,
        })
    return rows


def backup_rows(records: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for record in records:
        files = record.get("files") or []
        names = ", ".join(os.path.basename(f.get("original", ""))
                          for f in files if f.get("original"))
        summary = record.get("summary") or {}
        bits = ", ".join(
            f"{k}={v}" for k, v in summary.items()
            if k not in ("target_db",) and isinstance(v, (str, int, float, bool)))
        rows.append({
            "key": record.get("id", ""),
            "id": record.get("id", ""),
            "created": record.get("created_at", ""),
            "event": record.get("event", "import"),
            "kind": record.get("kind", ""),
            "target": os.path.basename(record.get("target", "")),
            "files": names or "(no existing files)",
            "summary": bits,
            "_record": record,
        })
    return rows


__all__ = [
    "MAPPING_COLUMNS", "PREVIEW_COLUMNS", "IMPORT_PLAN_COLUMNS", "AMEND_PLAN_COLUMNS",
    "BACKUP_COLUMNS", "configure_app_table", "install_app_table_sorting",
    "mapping_rows", "export_preview_rows",
    "import_plan_rows", "amend_plan_rows", "backup_rows", "STATUS_FG",
]
