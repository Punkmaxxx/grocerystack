"""Row helpers, sort semantics and table columns for Barcode Inventory.

Mirrors the Tk app's ``fmt_price`` / ``sort_rows`` / ``needs_lookup_highlight``
and row tag rules (not-found amber tint, audit catalog green/orange marks,
discontinued title prefix), built on top of :mod:`suiteqt.models`.
"""
from __future__ import annotations

import urllib.parse
from typing import Any, Iterable

from suiteqt.models import Column
from suiteqt.theme import PAL, PAL_DARK, register_theme_variants

from bridge import idb

coerce_flag_safe = idb.coerce_flag_safe

NOT_FOUND_BG = "#FFF8E1"
NOT_FOUND_FG = "#5C4A00"
AUDIT_NEW_BG = "#DCFCE7"
AUDIT_NEW_FG = "#166534"
AUDIT_MISSING_BG = "#FFEDD5"
AUDIT_MISSING_FG = "#9A3412"
ROW_EVEN_BG = PAL["card"]
ROW_ODD_BG = "#FAFAFA"

# (background, foreground) row tints; registered for in-place light/dark swap
TAG_COLORS = {
    "not-found": (NOT_FOUND_BG, NOT_FOUND_FG),
    "audit-new": (AUDIT_NEW_BG, AUDIT_NEW_FG),
    "audit-missing": (AUDIT_MISSING_BG, AUDIT_MISSING_FG),
    "even": (ROW_EVEN_BG, None),
    "odd": (ROW_ODD_BG, None),
}
TAG_COLORS_DARK = {
    "not-found": ("#4A3A12", "#FCD34D"),
    "audit-new": ("#14532D", "#86EFAC"),
    "audit-missing": ("#4A3A12", "#FCD34D"),
    "even": (PAL_DARK["card"], None),
    "odd": (PAL_DARK["row_odd"], None),
}
register_theme_variants(TAG_COLORS, dict(TAG_COLORS), TAG_COLORS_DARK)

DEFAULT_SPOILAGE_BASE_URL = "https://spoilage.example.invalid"

# Same sort keys as upstream scanner_app.SORT_KEYS.
SORT_KEYS = {
    "upc": lambda r: (r.get("upc") or "").lower(),
    "title": lambda r: (r.get("title") or "").lower(),
    "brand": lambda r: (r.get("brand") or "").lower(),
    "category": lambda r: (r.get("category") or "").lower(),
    "size": lambda r: (r.get("size") or "").lower(),
    "srp": lambda r: float(r.get("srp") or 0),
    "cost": lambda r: float(r.get("cost") or 0),
    "qty": lambda r: int(r.get("quantity_on_hand") or 0),
    "status": lambda r: status_display(r).lower(),
    "database": lambda r: (r.get("_db_label") or "").lower(),
}

# semantic colors for the Status pill column (foreground, background)
STATUS_PILL_COLORS = {
    "ok": ("#166534", "#DCFCE7"),
    "low": ("#92400E", "#FEF3C7"),
    "out": ("#991B1B", "#FEE2E2"),
    "negative": ("#7F1D1D", "#FECACA"),
    "new": ("#166534", "#DCFCE7"),
    "missing": ("#92400E", "#FEF3C7"),
    "not found": ("#92400E", "#FEF3C7"),
    "discontinued": ("#92400E", "#FEF3C7"),
}
STATUS_PILL_COLORS_DARK = {
    "ok": ("#86EFAC", "#14532D"),
    "low": ("#FCD34D", "#4A3A12"),
    "out": ("#FCA5A5", "#5B1F1F"),
    "negative": ("#FCA5A5", "#5B1F1F"),
    "new": ("#86EFAC", "#14532D"),
    "missing": ("#FCD34D", "#4A3A12"),
    "not found": ("#FCD34D", "#4A3A12"),
    "discontinued": ("#FCD34D", "#4A3A12"),
}
register_theme_variants(STATUS_PILL_COLORS, dict(STATUS_PILL_COLORS),
                        STATUS_PILL_COLORS_DARK)


def status_display(row: dict) -> str:
    """Human status chip value for a product row."""
    if coerce_flag_safe(row.get("discontinued")):
        return "Discontinued"
    tag = row.get("_tag") or ""
    if tag == "audit-new":
        return "New"
    if tag == "audit-missing":
        return "Missing"
    if tag == "not-found":
        return "Not found"
    try:
        qty = int(row.get("quantity_on_hand") or 0)
    except (TypeError, ValueError):
        qty = 0
    if qty < 0:
        return "NEGATIVE"
    if qty == 0:
        return "OUT"
    if qty <= 2:
        return "LOW"
    return "OK"


def fmt_price(value) -> str:
    if value is None or value == "":
        return ""
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def sort_rows(rows: Iterable[dict], column: str, descending: bool = False) -> list[dict]:
    """Return product rows sorted by a table column (case-insensitive, stable).

    Products still waiting for lookup information (``not_found`` and not marked
    manually populated) are always grouped after identified/manual rows, even
    when sorting a title/brand/category column whose blank values would
    otherwise put them at the top. The selected column ordering is preserved
    within each group. Unknown columns return a shallow copy unchanged.
    """
    key = SORT_KEYS.get(column)
    if key is None:
        return list(rows)
    items = list(rows)
    known = [r for r in items if not needs_lookup_highlight(r)]
    unknown = [r for r in items if needs_lookup_highlight(r)]
    known.sort(key=key, reverse=descending)
    unknown.sort(key=key, reverse=descending)
    return known + unknown


def needs_lookup_highlight(row: dict) -> bool:
    """Web-style "Not found" warning tint unless manually populated."""
    if coerce_flag_safe(row.get("manually_populated"), "manually_populated"):
        return False
    return (row.get("lookup_status") or "").strip().lower() != "found"


def display_title(row: dict) -> str:
    title = row.get("title") or "(unknown)"
    if coerce_flag_safe(row.get("discontinued")):
        title = "DISCONTINUED · " + title
    return title


def tag_for_row(row: dict, idx: int, audit_mode=False,
                scanned=frozenset(), new_set=frozenset()) -> str:
    """Row tag parity with upstream refresh_list()."""
    tag = ("not-found" if needs_lookup_highlight(row)
           else ("even" if idx % 2 == 0 else "odd"))
    if audit_mode:
        upc = row.get("upc")
        if audit_mode in ("product", True) and upc in new_set:
            tag = "audit-new"
        elif (audit_mode in ("lost", True) and scanned
              and upc not in scanned and upc not in new_set):
            tag = "audit-missing"
    return tag


def _tag_colors(tag: str):
    """Resolve row tint dynamically so light/dark theme changes apply."""
    if tag == "even":
        return PAL["card"], None
    if tag == "odd":
        return PAL["row_odd"], None
    return TAG_COLORS.get(tag, (PAL["card"], None))


def decorate_row(row: dict, idx: int, audit_mode: bool = False,
                 scanned=frozenset(), new_set=frozenset(),
                 db_label: str = "") -> dict:
    """Attach display/tint fields used by the table columns."""
    out = dict(row)
    tag = tag_for_row(out, idx, audit_mode, scanned, new_set)
    bg, fg = _tag_colors(tag)
    out["_tag"] = tag
    out["_bg"] = bg
    out["_fg"] = fg
    out["_title_display"] = display_title(out)
    out["_db_label"] = out.get("_db_label") or db_label
    return out


def _row_bg(row: dict, _idx: int):
    """Resolve row tint from its tag at paint time so live theme switches apply."""
    tag = row.get("_tag")
    if tag:
        return _tag_colors(tag)[0]
    return row.get("_bg")


def _row_fg(row: dict, _idx: int):
    tag = row.get("_tag")
    if tag:
        return _tag_colors(tag)[1]
    return row.get("_fg")


def table_columns() -> list[Column]:
    """The 10 main-table columns (9 Tk parity columns + Status pill)."""
    common = {"background": _row_bg, "foreground": _row_fg}
    return [
        Column("upc", "UPC/EAN", 136,
               display=lambda r: r.get("upc") or "",
               sort_value=SORT_KEYS["upc"], **common),
        Column("title", "Product", 250,
               display=lambda r: r.get("_title_display") or display_title(r),
               sort_value=SORT_KEYS["title"], **common),
        Column("brand", "Brand", 88,
               display=lambda r: r.get("brand") or "",
               sort_value=SORT_KEYS["brand"], **common),
        Column("category", "Category", 112,
               display=lambda r: r.get("category") or "",
               sort_value=SORT_KEYS["category"], **common),
        Column("size", "Size", 58,
               display=lambda r: r.get("size") or "",
               sort_value=SORT_KEYS["size"], **common),
        Column("srp", "SRP", 58, align="right",
               display=lambda r: fmt_price(r.get("srp")),
               sort_value=SORT_KEYS["srp"], **common),
        Column("cost", "Cost", 58, align="right",
               display=lambda r: fmt_price(r.get("cost")),
               sort_value=SORT_KEYS["cost"], **common),
        Column("qty", "Qty", 44, align="center",
               display=lambda r: str(int(r.get("quantity_on_hand") or 0)),
               sort_value=SORT_KEYS["qty"], **common),
        Column("status", "Status", 96, align="center",
               display=lambda r: status_display(r),
               sort_value=SORT_KEYS["status"], **common),
        Column("database", "Database", 100,
               display=lambda r: r.get("_db_label") or "",
               sort_value=SORT_KEYS["database"], **common),
    ]


def anomaly_rows(new_rows: Iterable[dict], missing_rows: Iterable[dict]) -> list[dict]:
    """Rows for the Audit anomalies listing (New / Missing)."""
    out: list[dict] = []
    for r in new_rows:
        out.append({
            "kind": "New",
            "upc": r.get("upc") or "",
            "title": r.get("title") or "(unknown)",
            "brand": r.get("brand") or "",
            "category": r.get("category") or "",
            "size": r.get("size") or "",
            "qty": int(r.get("quantity_on_hand") or 0),
        })
    for r in missing_rows:
        out.append({
            "kind": "Missing",
            "upc": r.get("upc") or "",
            "title": r.get("title") or "(unknown)",
            "brand": r.get("brand") or "",
            "category": r.get("category") or "",
            "size": r.get("size") or "",
            "qty": int(r.get("quantity_on_hand") or 0),
        })
    return out


def anomaly_columns() -> list[Column]:
    def bg(row, idx):
        return AUDIT_NEW_BG if row.get("kind") == "New" else AUDIT_MISSING_BG

    def fg(row, idx):
        return AUDIT_NEW_FG if row.get("kind") == "New" else AUDIT_MISSING_FG

    return [
        Column("upc", "UPC/EAN", 115, background=bg, foreground=fg),
        Column("title", "Product", 260, background=bg, foreground=fg),
        Column("brand", "Brand", 120, background=bg, foreground=fg),
        Column("category", "Category", 130, background=bg, foreground=fg),
        Column("size", "Size", 80, background=bg, foreground=fg),
        Column("qty", "Qty", 50, align="center", background=bg, foreground=fg),
    ]


def dq_issue_rows(report: dict) -> list[dict]:
    """Flatten a data_quality.analyze_products report into display rows."""
    out: list[dict] = []
    for group in report.get("duplicates") or []:
        rows = group.get("rows") or []
        first = rows[0] if rows else {}
        out.append({
            "kind": "Duplicate",
            "upc": group.get("upc") or "",
            "db_label": ", ".join(group.get("databases") or []),
            "title": first.get("title") or "(unknown)",
            "detail": f"Same UPC in {len(rows)} databases",
            "db_slug": first.get("db_slug") or "",
        })
    for field in ("vendor", "cost", "category"):
        for row in (report.get("missing") or {}).get(field) or []:
            out.append({
                "kind": f"Missing {field}",
                "upc": row.get("upc") or "",
                "db_label": row.get("db_label") or "",
                "title": row.get("title") or "(unknown)",
                "detail": f"Empty {field}",
                "db_slug": row.get("db_slug") or "",
            })
    for row in report.get("invalid_gtins") or []:
        reason = (row.get("gs1") or {}).get("reason") or "invalid GTIN"
        out.append({
            "kind": "Invalid GTIN",
            "upc": row.get("upc") or "",
            "db_label": row.get("db_label") or "",
            "title": row.get("title") or "(unknown)",
            "detail": reason,
            "db_slug": row.get("db_slug") or "",
        })
    return out


def dq_issue_columns() -> list[Column]:
    return [
        Column("kind", "Issue", 130),
        Column("db_label", "Database", 150),
        Column("upc", "UPC/EAN", 120),
        Column("title", "Product", 260),
        Column("detail", "Detail", 300),
    ]


def build_spoilage_check_link(base_url: str | None, upc: str, shelf: int,
                              backstock: int, total: int) -> str:
    """Web deep link for Spoilage Tracker Inventory check (placeholder base)."""
    base = (base_url or DEFAULT_SPOILAGE_BASE_URL).rstrip("/")
    query = urllib.parse.urlencode({
        "inventory_check": str(upc or ""),
        "shelf": max(0, int(shelf or 0)),
        "backstock": max(0, int(backstock or 0)),
        "total": max(0, int(total or 0)),
    })
    return f"{base}/spoilage/?{query}"


def spoilage_check_args(upc: str, shelf: int, backstock: int, total: int) -> list[str]:
    """Desktop CLI args for spoilage_app.py --inventory-check (same as bridge)."""
    return [
        "--inventory-check", str(upc or ""),
        "--shelf", str(max(0, int(shelf or 0))),
        "--backstock", str(max(0, int(backstock or 0))),
        "--total", str(max(0, int(total or 0))),
    ]


__all__ = [
    "DEFAULT_SPOILAGE_BASE_URL", "SORT_KEYS", "TAG_COLORS",
    "fmt_price", "sort_rows", "needs_lookup_highlight", "display_title",
    "tag_for_row", "decorate_row", "table_columns",
    "anomaly_rows", "anomaly_columns",
    "dq_issue_rows", "dq_issue_columns",
    "build_spoilage_check_link", "spoilage_check_args",
]
