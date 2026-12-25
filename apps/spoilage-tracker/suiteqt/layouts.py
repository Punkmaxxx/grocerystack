"""Responsive flow layout for wrap-on-resize toolbar rows.

A small QLayout that lays widgets left-to-right and wraps to a new line when
the available width is exhausted. Used for toolbars with many buttons so
labels never clip at narrower windows or larger system font scales.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QSizePolicy


class FlowLayout(QLayout):
    def __init__(self, parent=None, spacing: int = 6, align: str = "left"):
        super().__init__(parent)
        self._items = []
        self._spacing = int(spacing)
        self._align = align if align in ("left", "right", "center") else "left"
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(self._spacing)

    def addItem(self, item):  # noqa: N802 - Qt API
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self):  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, int(width), 0), True)

    def setGeometry(self, rect):  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        size = QSize()
        for item in self._items:
            if item.isEmpty():
                continue
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(),
                      margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        left = rect.x() + margins.left()
        top = rect.y() + margins.top()
        right = rect.right() - margins.right()
        avail = max(0, right - left + 1)
        items = [item for item in self._items if not item.isEmpty()]
        rows: list[list[tuple[object, QSize]]] = []
        row: list[tuple[object, QSize]] = []
        row_width = 0
        for item in items:
            hint = item.sizeHint()
            width = hint.width()
            add = width if not row else width + self._spacing
            if row and row_width + add > avail:
                rows.append(row)
                row = [(item, hint)]
                row_width = width
            else:
                row.append((item, hint))
                row_width += add
        if row:
            rows.append(row)
        y = top
        for r in rows:
            row_width = sum(h.width() for _i, h in r) + self._spacing * max(0, len(r) - 1)
            if self._align == "right":
                x = left + max(0, avail - row_width)
            elif self._align == "center":
                x = left + max(0, (avail - row_width) // 2)
            else:
                x = left
            line_height = 0
            for item, hint in r:
                if not test_only:
                    item.setGeometry(QRect(QPoint(x, y), hint))
                x += hint.width() + self._spacing
                line_height = max(line_height, hint.height())
            y += line_height + self._spacing
        if not rows:
            return margins.top() + margins.bottom()
        return y - top - self._spacing + margins.top() + margins.bottom()


__all__ = ["FlowLayout"]
