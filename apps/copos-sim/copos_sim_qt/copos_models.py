"""Table column specs + CoPOS sorting helpers for the CoPOS simulator port.

Sorting mirrors the Tk ``SimApp._sort_rows`` / ``_toggle_sort`` semantics: rows
are sorted by a per-table key map, numeric columns parse ``$``/``%``/commas,
string compares are case-folded and blank cells always sort last.  Tables are
rendered with the shared :mod:`suiteqt.models` ``ListTableModel``/``Column``.
"""
from __future__ import annotations

from PySide6.QtGui import QColor

from copos_style import FG_DIM, RED
from suiteqt.models import Column

MAX_TABLE_ROWS = 3000


# ── value helpers (same as Tk ``_row_val`` / ``_money`` / ``_num``) ───
def row_val(row, key, default=""):
    """Read a key from either a sqlite3.Row or a plain dict."""
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key] if key in row.keys() else default
    except Exception:  # noqa: BLE001 - tolerate odd rows
        return default


def fmt_money(v) -> str:
    if v is None or v == "":
        return ""
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return str(v)


def fmt_num(v) -> str:
    if v is None or v == "":
        return ""
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v)


def _num_or_none(v):
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ── sorting helpers ───────────────────────────────────────────────────
def sort_cell_value(value, numeric: bool):
    """Sort key for one cell; numeric columns fall back to text on junk."""
    if numeric:
        s = str(value).strip().replace(",", "").replace("$", "").replace("%", "")
        try:
            return (0, float(s))
        except ValueError:
            return (1, str(value).casefold())
    return (0, str(value).casefold())


def sort_rows_for(rows, key_map, state):
    """Sort all rows for a table; blank cells always go last."""
    col = state.get("col")
    if not col or col not in key_map:
        return list(rows)
    getter, numeric = key_map[col]
    nonblank = []
    blanks = []
    for row in rows:
        try:
            value = getter(row)
        except Exception:  # noqa: BLE001 - tolerate odd/dirty rows
            value = None
        if value is None or (isinstance(value, str) and not value.strip()):
            blanks.append(row)
        else:
            nonblank.append((sort_cell_value(value, numeric), row))
    nonblank.sort(key=lambda pair: pair[0], reverse=bool(state.get("desc")))
    return [r for _, r in nonblank] + blanks


def toggle_sort(states: dict, table_key: str, col: str) -> dict:
    """Flip asc/desc when the same column is re-selected, else restart ascending."""
    st = states.setdefault(table_key, {"col": None, "desc": False})
    if st.get("col") == col:
        st["desc"] = not st.get("desc", False)
    else:
        st["col"] = col
        st["desc"] = False
    return st


# Per-table sort key maps: column -> (value getter, numeric?)
ITEM_SORT_KEYS = {
    "code": (lambda r: row_val(r, "code"), False),
    "description": (lambda r: row_val(r, "description"), False),
    "dept": (lambda r: row_val(r, "department"), True),
    "category": (lambda r: row_val(r, "category_code"), False),
    "brand": (lambda r: row_val(r, "brand_display") or row_val(r, "brand_code"), False),
    "cost": (lambda r: row_val(r, "unit_cost"), True),
    "srp": (lambda r: row_val(r, "unit_srp"), True),
    "qoh": (lambda r: row_val(r, "qty_on_hand"), True),
    "active": (lambda r: row_val(r, "active", "Y"), False),
    "item_int": (lambda r: row_val(r, "item_int"), True),
    "src": (lambda r: row_val(r, "source_db") or "CoPOS", False),
}

CATEGORY_SORT_KEYS = {
    "code": (lambda r: row_val(r, "code"), False),
    "description": (lambda r: row_val(r, "description"), False),
    "food": (lambda r: row_val(r, "food_item"), False),
    "rw": (lambda r: row_val(r, "random_weight"), False),
    "margin": (lambda r: row_val(r, "margin"), True),
    "int": (lambda r: row_val(r, "category_int"), True),
}

INVENTORY_SORT_KEYS = {
    "code": (lambda r: row_val(r, "code"), False),
    "description": (lambda r: row_val(r, "description"), False),
    "qty": (lambda r: row_val(r, "qty_on_hand"), True),
    "reorder": (lambda r: row_val(r, "reorder_level"), True),
    "status": (lambda r: inventory_status(r), False),
    "location": (lambda r: row_val(r, "location"), False),
    "dept": (lambda r: row_val(r, "department"), True),
    "category": (lambda r: row_val(r, "category_code"), False),
}

LOCATION_SORT_KEYS = {
    "code": (lambda r: row_val(r, "location_code"), False),
    "description": (lambda r: row_val(r, "description"), False),
    "feet": (lambda r: row_val(r, "linear_feet"), True),
}


# ── row colour rules ──────────────────────────────────────────────────
def _is_active(row) -> bool:
    return str(row_val(row, "active", "Y") or "Y") != "N"


def active_status(row) -> str:
    """Display label for the Active status pill."""
    return "Active" if row_val(row, "active", "Y") != "N" else "Inactive"


def inventory_status(row) -> str:
    """OK / LOW / OUT stock-status pill from QOH vs reorder level."""
    qty = _num_or_none(row_val(row, "qty_on_hand", 0))
    if qty is None:
        return "OUT"
    qty = float(qty)
    if qty <= 0:
        return "OUT"
    reorder = _num_or_none(row_val(row, "reorder_level", 0)) or 0.0
    if reorder > 0 and qty <= float(reorder):
        return "LOW"
    return "OK"


def item_foreground(row, _idx=0):
    if not _is_active(row):
        return QColor(FG_DIM)
    if (_num_or_none(row_val(row, "qty_on_hand", 0)) or 0.0) < 0:
        return QColor(RED)
    return None


def inventory_foreground(row, _idx=0):
    if (_num_or_none(row_val(row, "qty_on_hand", 0)) or 0.0) <= 0:
        return QColor(RED)
    return None


# ── column specs ──────────────────────────────────────────────────────
def _text(key):
    return lambda r: "" if row_val(r, key) is None else str(row_val(r, key))


def _money_col(key):
    return lambda r: fmt_money(row_val(r, key))


def _num_col(key):
    return lambda r: fmt_num(row_val(r, key))


def item_columns() -> list[Column]:
    return [
        Column("code", "Item Code", 115, display=_text("code"),
               sort_value=ITEM_SORT_KEYS["code"][0], foreground=item_foreground),
        Column("description", "Description", 250, display=_text("description"),
               sort_value=ITEM_SORT_KEYS["description"][0], foreground=item_foreground),
        Column("dept", "Dept", 45, display=_text("department"),
               sort_value=ITEM_SORT_KEYS["dept"][0], foreground=item_foreground),
        Column("category", "Category", 75, display=_text("category_code"),
               sort_value=ITEM_SORT_KEYS["category"][0], foreground=item_foreground),
        Column("brand", "Brand", 75,
               display=lambda r: str(row_val(r, "brand_display") or row_val(r, "brand_code") or ""),
               sort_value=ITEM_SORT_KEYS["brand"][0], foreground=item_foreground),
        Column("cost", "Cost", 62, display=_money_col("unit_cost"), align="right",
               sort_value=ITEM_SORT_KEYS["cost"][0], foreground=item_foreground),
        Column("srp", "SRP", 62, display=_money_col("unit_srp"), align="right",
               sort_value=ITEM_SORT_KEYS["srp"][0], foreground=item_foreground),
        Column("qoh", "QOH", 55, display=_num_col("qty_on_hand"), align="right",
               sort_value=ITEM_SORT_KEYS["qoh"][0], foreground=item_foreground),
        Column("active", "Status", 76, align="center", display=active_status,
               sort_value=ITEM_SORT_KEYS["active"][0], foreground=item_foreground),
        Column("item_int", "Int#", 50,
               display=lambda r: "" if row_val(r, "item_int") is None else str(row_val(r, "item_int")),
               sort_value=ITEM_SORT_KEYS["item_int"][0], foreground=item_foreground),
        Column("src", "Source DB", 100,
               display=lambda r: str(row_val(r, "source_db") or "CoPOS"),
               sort_value=ITEM_SORT_KEYS["src"][0], foreground=item_foreground),
    ]


def _opt_text(key):
    return lambda r: "" if row_val(r, key) is None else str(row_val(r, key))


def category_columns() -> list[Column]:
    return [
        Column("code", "Category Code", 120, display=_text("code"),
               sort_value=CATEGORY_SORT_KEYS["code"][0]),
        Column("description", "Description", 360, display=_text("description"),
               sort_value=CATEGORY_SORT_KEYS["description"][0]),
        Column("food", "Food Items", 90, display=_text("food_item"),
               sort_value=CATEGORY_SORT_KEYS["food"][0]),
        Column("rw", "R/Wt Items", 100, display=_text("random_weight"),
               sort_value=CATEGORY_SORT_KEYS["rw"][0]),
        Column("margin", "Margin", 80, display=_num_col("margin"), align="right",
               sort_value=CATEGORY_SORT_KEYS["margin"][0]),
        Column("int", "Int#", 60, display=_opt_text("category_int"),
               sort_value=CATEGORY_SORT_KEYS["int"][0]),
    ]


def inventory_columns() -> list[Column]:
    return [
        Column("code", "Item Code", 120, display=_text("code"),
               sort_value=INVENTORY_SORT_KEYS["code"][0], foreground=inventory_foreground),
        Column("description", "Description", 280, display=_text("description"),
               sort_value=INVENTORY_SORT_KEYS["description"][0], foreground=inventory_foreground),
        Column("qty", "QOH", 65, display=_num_col("qty_on_hand"), align="right",
               sort_value=INVENTORY_SORT_KEYS["qty"][0], foreground=inventory_foreground),
        Column("reorder", "Re-Order", 75, display=_num_col("reorder_level"), align="right",
               sort_value=INVENTORY_SORT_KEYS["reorder"][0], foreground=inventory_foreground),
        Column("status", "Status", 80, align="center", display=inventory_status,
               sort_value=INVENTORY_SORT_KEYS["status"][0], foreground=inventory_foreground),
        Column("location", "Location", 95, display=_text("location"),
               sort_value=INVENTORY_SORT_KEYS["location"][0], foreground=inventory_foreground),
        Column("dept", "Dept", 50, display=_text("department"),
               sort_value=INVENTORY_SORT_KEYS["dept"][0], foreground=inventory_foreground),
        Column("category", "Category", 90, display=_text("category_code"),
               sort_value=INVENTORY_SORT_KEYS["category"][0], foreground=inventory_foreground),
    ]


def location_columns() -> list[Column]:
    return [
        Column("code", "Location Code", 150, display=_text("location_code"),
               sort_value=LOCATION_SORT_KEYS["code"][0]),
        Column("description", "Description", 460, display=_text("description"),
               sort_value=LOCATION_SORT_KEYS["description"][0]),
        Column("feet", "Linear Feet", 120, display=_num_col("linear_feet"), align="right",
               sort_value=LOCATION_SORT_KEYS["feet"][0]),
    ]


__all__ = [
    "MAX_TABLE_ROWS", "row_val", "fmt_money", "fmt_num", "sort_cell_value",
    "sort_rows_for", "toggle_sort", "ITEM_SORT_KEYS", "CATEGORY_SORT_KEYS",
    "INVENTORY_SORT_KEYS", "LOCATION_SORT_KEYS", "item_columns",
    "category_columns", "inventory_columns", "location_columns",
    "item_foreground", "inventory_foreground",
]
