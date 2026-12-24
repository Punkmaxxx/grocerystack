"""Table model + sorting helpers for the PySide6 Spoilage Tracker prototype.

Row shape is the grouped listing produced by ``spoilage_db.group_entries``
(same as the Tk app's display rows); the data layer stays untouched.
"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor

from suiteqt.theme import (
    LEVEL_COLORS,
    LEVEL_COLORS_DARK,
    LEVEL_COLORS_LIGHT,
    PAL,
    register_theme_variants,
    ui_font,
)

# foreground/background pairs for the Status pill delegate (LEVEL_COLORS are bg/fg)
EXPIRY_PILL_COLORS = {
    "expired": (LEVEL_COLORS_LIGHT["expired"][1], LEVEL_COLORS_LIGHT["expired"][0]),
    "today": (LEVEL_COLORS_LIGHT["today"][1], LEVEL_COLORS_LIGHT["today"][0]),
    "tomorrow": (LEVEL_COLORS_LIGHT["tomorrow"][1], LEVEL_COLORS_LIGHT["tomorrow"][0]),
    "two_days": (LEVEL_COLORS_LIGHT["two_days"][1], LEVEL_COLORS_LIGHT["two_days"][0]),
    "upcoming": ("#92400E", "#FEF3C7"),
    "ok": ("#166534", "#DCFCE7"),
}
EXPIRY_PILL_COLORS_DARK = {
    "expired": (LEVEL_COLORS_DARK["expired"][1], LEVEL_COLORS_DARK["expired"][0]),
    "today": (LEVEL_COLORS_DARK["today"][1], LEVEL_COLORS_DARK["today"][0]),
    "tomorrow": (LEVEL_COLORS_DARK["tomorrow"][1], LEVEL_COLORS_DARK["tomorrow"][0]),
    "two_days": (LEVEL_COLORS_DARK["two_days"][1], LEVEL_COLORS_DARK["two_days"][0]),
    "upcoming": ("#FCD34D", "#4A3A12"),
    "ok": ("#86EFAC", "#14532D"),
}
register_theme_variants(EXPIRY_PILL_COLORS, dict(EXPIRY_PILL_COLORS),
                        EXPIRY_PILL_COLORS_DARK)

# (key, heading, width) — identical to SpoilageApp.COLUMNS in spoilage_app.py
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
KEYS = [c[0] for c in COLUMNS]
COL_INDEX = {k: i for i, k in enumerate(KEYS)}

SORT_KEYS = {
    "status": lambda r: (int(r.get("days_until") or 0), r.get("expiration_date") or ""),
    "expires": lambda r: r.get("expiration_date") or "",
    "upc": lambda r: (r.get("upc") or "").lower(),
    "title": lambda r: (r.get("title") or "").lower(),
    "brand": lambda r: (r.get("brand") or "").lower(),
    "category": lambda r: (r.get("category") or "").lower(),
    "stock": lambda r: int(r.get("remaining_quantity", r.get("quantity") or 0)),
    "shelfback": lambda r: (
        int(r.get("shelf_remaining", r.get("quantity") or 0)),
        int(r.get("backstock_remaining", 0)),
    ),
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


def format_logged(ts: str) -> str:
    """Short local timestamp for the 'Logged' column."""
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%m-%d %H:%M")
    except Exception:
        return (ts or "")[:16]


def shelfback_text(row: dict) -> str:
    shelf = int(row.get("shelf_remaining") or 0)
    back = int(row.get("backstock_remaining") or 0)
    return f"S {shelf} · B {back}"


def stock_text(row: dict) -> str:
    stock = int(row.get("remaining_quantity", row.get("quantity", 0)) or 0)
    thrown = int(row.get("thrown_away") or 0)
    return str(stock) + (f" (-{thrown})" if thrown else "")


def display_values(row: dict) -> list[str]:
    return [
        row.get("status") or "",
        row.get("expiration_date") or "",
        row.get("upc") or "",
        row.get("title") or "(unknown product)",
        row.get("brand") or "",
        row.get("category") or "",
        stock_text(row),
        shelfback_text(row),
        " ".join(str(row.get("note") or "").split()),
        row.get("source_db") or "",
        format_logged(row.get("recorded_at") or ""),
    ]


class ExpiryTableModel(QAbstractTableModel):
    """Read-only model of grouped expiration rows with expiry-level colors."""

    def __init__(self, rows: list[dict] | None = None, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = list(rows or [])

    # ---------- data plumbing ----------
    def set_rows(self, rows: list[dict]) -> None:
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def group_at(self, row: int) -> dict | None:
        if 0 <= row < len(self.rows):
            return self.rows[row]
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section][1]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        key = KEYS[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return display_values(row)[index.column()]
        if role == Qt.ItemDataRole.UserRole:
            return row.get("key")
        if role == Qt.ItemDataRole.ToolTipRole:
            if key == "note":
                return row.get("note") or ""
            return f"{row.get('title') or row.get('upc')} — UPC {row.get('upc')}"
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if key == "stock":
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        level = row.get("level") or "ok"
        if role == Qt.ItemDataRole.BackgroundRole:
            if level in LEVEL_COLORS:
                return QColor(LEVEL_COLORS[level][0])
            return QColor(PAL["card"]) if index.row() % 2 == 0 else QColor(PAL["row_odd"])
        if role == Qt.ItemDataRole.ForegroundRole and level in LEVEL_COLORS:
            return QColor(LEVEL_COLORS[level][1])
        if role == Qt.ItemDataRole.FontRole:
            if int(row.get("thrown_away") or 0) > 0:
                f = ui_font()
                f.setStrikeOut(True)
                return f
        return None
