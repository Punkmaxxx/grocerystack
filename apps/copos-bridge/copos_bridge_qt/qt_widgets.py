"""Tiny shared Qt widgets for the CoPOS Bridge port."""
from __future__ import annotations

import os

from PySide6.QtWidgets import QCheckBox, QFrame, QGridLayout, QWidget

from suiteqt.widgets import label


def panel() -> QFrame:
    """Light card panel (QFrame#panel from the suite theme)."""
    frame = QFrame()
    frame.setObjectName("panel")
    return frame


class ScopeBoxes(QWidget):
    """Checkbox grid of local databases; the app owns the checked state.

    ``on_toggle(slug, checked, checkbox)`` is called when the user toggles a
    box so both the Export and Import tabs stay in sync.
    """

    def __init__(self, on_toggle, parent=None):
        super().__init__(parent)
        self._on_toggle = on_toggle
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(4)
        self.boxes: dict[str, QCheckBox] = {}

    @staticmethod
    def slug_for(database: dict) -> str:
        return database.get("slug") or os.path.splitext(
            os.path.basename(database.get("file", "")))[0]

    def clear(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.boxes = {}

    def rebuild(self, databases: list[dict], state: dict) -> None:
        self.clear()
        if not databases:
            self.grid.addWidget(label("(no databases loaded)", "muted"), 0, 0)
            return
        for index, db in enumerate(databases):
            slug = self.slug_for(db)
            box = QCheckBox(f"{db.get('label', slug)} ({db.get('count', 0)})")
            box.setChecked(bool(state.get(slug, True)))
            box.toggled.connect(
                lambda checked, s=slug, b=box: self._on_toggle(s, checked, b))
            self.grid.addWidget(box, index // 4, index % 4)
            self.boxes[slug] = box

    def set_checked(self, slug: str, checked: bool, source=None) -> None:
        box = self.boxes.get(slug)
        if box is None:
            return
        if box is not source:
            box.blockSignals(True)
            box.setChecked(bool(checked))
            box.blockSignals(False)


__all__ = ["panel", "ScopeBoxes"]
