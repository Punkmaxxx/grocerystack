"""Generic table model + column spec + sorting/table helpers for SuiteQt apps."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QHeaderView, QTableView

from suiteqt.theme import PAL

ALIGN_MAP = {"left": Qt.AlignmentFlag.AlignLeft, "right": Qt.AlignmentFlag.AlignRight,
             "center": Qt.AlignmentFlag.AlignCenter}


@dataclass
class Column:
    """One table column.

    ``display(row)`` returns the display string; ``sort_value(row)`` the value
    used by :func:`sort_rows`; optional role callbacks return a QColor / color
    string / QFont or ``None`` for defaults.
    """
    key: str
    label: str
    width: int = 100
    align: str = "left"
    display: Callable[[dict], str] | None = None
    sort_value: Callable[[dict], Any] | None = None
    tooltip: Callable[[dict], str] | None = None
    background: Callable[[dict, int], Any] | None = None
    foreground: Callable[[dict, int], Any] | None = None
    font: Callable[[dict, int], QFont | None] | None = None

    def text(self, row: dict) -> str:
        if self.display is not None:
            return self.display(row)
        value = row.get(self.key)
        if value is None:
            return ""
        return str(value)

    def sortable_value(self, row: dict) -> Any:
        if self.sort_value is not None:
            return self.sort_value(row)
        value = row.get(self.key)
        return "" if value is None else value


def sort_rows(rows: Iterable[dict], column: Column | str, descending: bool = False,
              columns: Iterable[Column] | None = None) -> list[dict]:
    """Stable, case-insensitive sort of row dicts using a Column's sort_value."""
    if isinstance(column, Column):
        col = column
    else:
        lookup = {c.key: c for c in (columns or [])}
        col = lookup.get(column)
    if col is None:
        return list(rows)

    def key(row: dict):
        value = col.sortable_value(row)
        if isinstance(value, (int, float)):
            return (0, value)
        return (1, str(value).lower())

    try:
        return sorted(rows, key=key, reverse=descending)
    except Exception:
        return list(rows)


def _qcolor(value) -> QColor | None:
    if value is None:
        return None
    return value if isinstance(value, QColor) else QColor(str(value))


class ListTableModel(QAbstractTableModel):
    """Read-only model over a list of dicts with per-column role callbacks."""

    def __init__(self, columns: list[Column], rows: list[dict] | None = None,
                 row_key: str = "key", parent=None):
        super().__init__(parent)
        self.columns = list(columns)
        self.by_key = {c.key: c for c in self.columns}
        self.row_key = row_key
        self.rows: list[dict] = list(rows or [])

    # -- plumbing -----------------------------------------------------
    def set_rows(self, rows: list[dict]) -> None:
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def row_at(self, row: int) -> dict | None:
        if 0 <= row < len(self.rows):
            return self.rows[row]
        return None

    def index_of_key(self, key) -> int:
        for i, row in enumerate(self.rows):
            if row.get(self.row_key) == key:
                return i
        return -1

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(self.columns):
                return self.columns[section].label
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        col = self.columns[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return col.text(row)
        if role == Qt.ItemDataRole.UserRole:
            return row.get(self.row_key)
        if role == Qt.ItemDataRole.ToolTipRole:
            return col.tooltip(row) if col.tooltip else None
        if role == Qt.ItemDataRole.TextAlignmentRole:
            flag = ALIGN_MAP.get(col.align, Qt.AlignmentFlag.AlignLeft)
            return int(flag | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.BackgroundRole:
            if col.background:
                return _qcolor(col.background(row, index.row()))
            return None
        if role == Qt.ItemDataRole.ForegroundRole:
            if col.foreground:
                return _qcolor(col.foreground(row, index.row()))
            return None
        if role == Qt.ItemDataRole.FontRole:
            if col.font:
                return col.font(row, index.row())
            return None
        return None


def configure_table_view(view: QTableView, model: ListTableModel,
                         select_rows: bool = True, single: bool = True) -> None:
    """Standard QTableView setup: hidden row header, no grid, sort indicator shown."""
    view.setModel(model)
    if select_rows:
        view.setSelectionBehavior(view.SelectionBehavior.SelectRows)
    view.setSelectionMode(view.SelectionMode.SingleSelection if single
                          else view.SelectionMode.ExtendedSelection)
    view.setShowGrid(False)
    view.setSortingEnabled(False)
    view.verticalHeader().setVisible(False)
    header = view.horizontalHeader()
    header.setHighlightSections(False)
    header.setSortIndicatorShown(True)
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)


def autosize_columns(view: QTableView, columns: list[Column],
                     caps: dict[str, int] | None = None, stretch_key: str | None = None,
                     extra: int = 6, precision: int = 250, min_width: bool = True) -> None:
    """Fit columns to their content once; caps limit wide columns; stretch_key fills."""
    header = view.horizontalHeader()
    header.setResizeContentsPrecision(precision)
    view.resizeColumnsToContents()
    for i, col in enumerate(columns):
        if stretch_key and col.key == stretch_key:
            continue
        width = max(view.columnWidth(i) + extra, col.width if min_width else 0)
        if caps and col.key in caps:
            width = min(width, caps[col.key])
        view.setColumnWidth(i, width)
    if stretch_key:
        idx = next((i for i, c in enumerate(columns) if c.key == stretch_key), None)
        if idx is not None:
            header.setSectionResizeMode(idx, QHeaderView.ResizeMode.Stretch)


def set_sort_indicator(view: QTableView, columns: list[Column], key: str, descending: bool = False) -> None:
    idx = next((i for i, c in enumerate(columns) if c.key == key), None)
    if idx is None:
        return
    order = Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder
    view.horizontalHeader().setSortIndicator(idx, order)


def qfont_strikeout(size: float | None = None) -> QFont:
    from suiteqt import theme

    font = theme.ui_font() if size is None else theme.ui_font(float(size) / 10.0)
    font.setStrikeOut(True)
    return font


def qcolor_between(level: str, colors: dict[str, tuple[str, str]]) -> tuple[QColor, QColor] | None:
    """Return (background, foreground) QColors for a level key, or None."""
    pair = colors.get(level)
    if not pair:
        return None
    return QColor(pair[0]), QColor(pair[1])


def alternating_background(row_index: int, odd_color: str = "#FAFAFA") -> QColor:
    return QColor(PAL["card"]) if row_index % 2 == 0 else QColor(odd_color)


__all__ = [
    "Column", "ListTableModel", "sort_rows", "configure_table_view", "autosize_columns",
    "set_sort_indicator", "qfont_strikeout", "qcolor_between", "alternating_background",
]
