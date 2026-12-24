"""Shared table enhancements for SuiteQt apps.

Provides:
* ``notify(window, message)`` — non-blocking overlay toast/snackbar.
* ``ColumnController`` — column show/hide, drag reorder, pinned first column,
  resize persistence in ``QSettings``, and a ready-made Columns menu.
* ``enable_frozen_first_column(view)`` — a sticky left column overlaying the
  first column of a QTableView while the rest scrolls horizontally.
* ``install_table_copy(view)`` + copy helpers — Ctrl+C, context menu actions
  (Copy cell / Copy UPC, Copy row as TSV, Copy selection as TSV).
"""
from __future__ import annotations

import json
import os

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHeaderView,
    QLabel,
    QMenu,
    QMainWindow,
    QTableView,
    QWidget,
)

from suiteqt import theme
from suiteqt.theme import BADGE_COLORS, PAL


# ── non-blocking toast/snackbar ───────────────────────────────────────
_TOAST_STYLES = {
    "info": (PAL["text"], PAL["card"], PAL["border"]),
    "success": (BADGE_COLORS["ok"][0], BADGE_COLORS["ok"][1], "#86EFAC"),
    "warning": (BADGE_COLORS["warn"][0], BADGE_COLORS["warn"][1], "#FCD34D"),
    "error": (BADGE_COLORS["bad"][0], BADGE_COLORS["bad"][1], "#FCA5A5"),
}


def notify(target, message: str, kind: str = "info", ms: int = 2600) -> QLabel | None:
    """Show a small, non-blocking toast over *target* for *ms* milliseconds.

    The toast is a frameless rounded label parented to the window's central
    widget, positioned bottom-centre.  Subsequent calls replace its text and
    restart the timer.  The audit/activity log remains the detailed record.
    """
    text = str(message or "").strip()
    if not text:
        return None
    window = target.window() if isinstance(target, QWidget) else target
    if window is None:
        return None
    parent = window.centralWidget() if isinstance(window, QMainWindow) else window
    if parent is None:
        parent = window
    fg, bg, border = _TOAST_STYLES.get(kind, _TOAST_STYLES["info"])
    label = getattr(window, "_suite_toast_label", None)
    try:
        if label is None or label.parent() is not parent:
            raise RuntimeError
        label.isHidden()  # touch C++ object
    except (RuntimeError, AttributeError):
        label = QLabel(parent)
        label.setObjectName("toast")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        label.setWordWrap(False)
        window._suite_toast_label = label
    label.setText(text)
    label.setStyleSheet(
        f"QLabel#toast {{ background: {bg}; color: {fg}; border: 1px solid {border};"
        f" border-radius: 11px; padding: 6px 16px; {theme.font_css(0.92)} }}"
    )
    label.setMaximumWidth(max(240, parent.width() - 32))
    label.adjustSize()
    x = max(12, (parent.width() - label.width()) // 2)
    y = max(12, parent.height() - label.height() - 30)
    label.move(x, y)
    label.raise_()
    label.show()

    timer = getattr(window, "_suite_toast_timer", None)
    try:
        if timer is None:
            raise RuntimeError
        timer.isActive()
    except (RuntimeError, AttributeError):
        timer = QTimer(window)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda w=window: _hide_toast(
            getattr(w, "_suite_toast_label", None)))
        window._suite_toast_timer = timer
    timer.start(int(ms or 2600))
    return label


def _hide_toast(label: QLabel | None) -> None:
    if label is None:
        return
    try:
        label.hide()
    except RuntimeError:
        pass


# ── column visibility / drag reorder / widths persistence ────────────
class ColumnController(QObject):
    """Manage movable, hideable, persisted table columns.

    * ``columns`` is a list of model ``Column`` objects (using ``.key`` and
      ``.label``) or ``(key, label)`` pairs.
    * ``settings`` may be a ``QSettings`` instance (tests pass a temp INI-file
      settings object).  Otherwise a ``QSettings("GrocerySuite",
      "GrocerySuite")`` is used, except under offscreen/minimal Qt backends
      where persistence defaults off unless ``SUITEQT_PERSIST_COLUMNS=1``.
    * ``pinned_key`` keeps that column pinned as the first visual column
      (also used by the sticky/frozen first column feature).
    """

    def __init__(self, view: QTableView, columns, settings_key: str | None = None,
                 parent=None, settings: QSettings | None = None,
                 pinned_key: str | None = None, default_hidden=()):
        super().__init__(parent or view)
        self.view = view
        self.header = view.horizontalHeader()
        self.columns = list(columns)
        self.keys: list[str] = []
        self.labels: dict[str, str] = {}
        for col in self.columns:
            if isinstance(col, (tuple, list)):
                key, label = col[0], col[1]
            else:
                key = getattr(col, "key", None) or str(col)
                label = getattr(col, "label", None) or key
            self.keys.append(str(key))
            self.labels[str(key)] = str(label)
        self.key_to_index = {key: idx for idx, key in enumerate(self.keys)}
        self.index_to_key = {idx: key for idx, key in enumerate(self.keys)}
        self.settings_key = settings_key or "default"
        self.pinned_key = pinned_key if pinned_key in self.key_to_index else (
            self.keys[0] if self.keys else None)
        self._updating = False

        backend = QApplication.platformName() if QApplication.instance() else ""
        persist_ok = os.environ.get("SUITEQT_PERSIST_COLUMNS") == "1" or backend not in (
            "offscreen", "minimal", "")
        if settings is not None:
            self.settings = settings
        elif persist_ok:
            self.settings = QSettings("GrocerySuite", "GrocerySuite")
        else:
            self.settings = None

        # All columns interactive (no Stretch) so every heading resizes the
        # same way, in the same direction, including the widest text column.
        header = self.header
        header.setSectionsMovable(True)
        header.setStretchLastSection(False)
        for idx in range(len(self.keys)):
            header.setSectionResizeMode(idx, QHeaderView.ResizeMode.Interactive)

        self.default_order = list(range(len(self.keys)))
        self.default_widths = {key: max(40, int(view.columnWidth(idx)))
                               for idx, key in enumerate(self.keys)}
        self.default_hidden = {str(k) for k in default_hidden if str(k) in self.key_to_index}

        # current state
        self._hidden: set[str] = set(self.default_hidden)
        self._order: list[str] = list(self.keys)
        self._widths: dict[str, int] = dict(self.default_widths)

        header.sectionResized.connect(self._on_section_resized)
        header.sectionMoved.connect(self._on_section_moved)
        self._load()

    # -- menu -----------------------------------------------------------
    def build_menu(self, parent: QWidget | None = None) -> QMenu:
        menu = QMenu(parent or self.view)
        self._menu = menu
        self._actions: dict[str, QAction] = {}
        for key in self.keys:
            act = QAction(self.labels.get(key, key), menu)
            act.setCheckable(True)
            act.setChecked(not self.view.isColumnHidden(self.key_to_index[key]))
            act.toggled.connect(
                lambda checked, k=key: self.set_column_visible(k, bool(checked)))
            menu.addAction(act)
            self._actions[key] = act
        menu.addSeparator()
        show_all = QAction("Show all columns", menu)
        show_all.triggered.connect(lambda checked=False: self.show_all_columns())
        menu.addAction(show_all)
        reset = QAction("Reset column order & widths", menu)
        reset.triggered.connect(lambda checked=False: self.reset_columns())
        menu.addAction(reset)
        self._show_all_action = show_all
        self._reset_action = reset
        return menu

    def action_for(self, key: str) -> QAction | None:
        return getattr(self, "_actions", {}).get(key)

    # -- visibility -----------------------------------------------------
    def set_column_visible(self, key: str, visible: bool) -> None:
        if key not in self.key_to_index:
            return
        idx = self.key_to_index[key]
        if not visible and sum(1 for i in range(len(self.keys))
                               if not self.view.isColumnHidden(i)) <= 1:
            # Always keep at least one column visible.
            act = getattr(self, "_actions", {}).get(key)
            if act is not None and not self._updating:
                self._updating = True
                act.setChecked(True)
                self._updating = False
            return
        self.view.setColumnHidden(idx, not visible)
        if visible:
            self._hidden.discard(key)
        else:
            self._hidden.add(key)
        if key == self.pinned_key:
            self._refresh_frozen()
        act = getattr(self, "_actions", {}).get(key)
        if act is not None and act.isChecked() != bool(visible) and not self._updating:
            self._updating = True
            act.setChecked(bool(visible))
            self._updating = False
        self._save()

    def show_all_columns(self) -> None:
        for key in self.keys:
            self.set_column_visible(key, True)

    def reset_columns(self) -> None:
        self._updating = True
        try:
            # restore left-to-right logical order and keep pinned first
            for desired_visual, logical in enumerate(range(len(self.keys))):
                current_visual = self.header.visualIndex(logical)
                if current_visual != desired_visual:
                    self.header.moveSection(current_visual, desired_visual)
            for idx, key in enumerate(self.keys):
                self.view.setColumnHidden(idx, False)
                self.view.setColumnWidth(idx, self.default_widths.get(key, 90))
            self._hidden = set(self.default_hidden)
            for key in self._hidden:
                self.view.setColumnHidden(self.key_to_index[key], True)
            self._widths = dict(self.default_widths)
            self._order = list(self.keys)
            for key, act in getattr(self, "_actions", {}).items():
                act.setChecked(key not in self._hidden)
        finally:
            self._updating = False
        self._refresh_frozen()
        self._save()

    # -- persistence ----------------------------------------------------
    def _storage_key(self) -> str:
        return f"columns/{self.settings_key}"

    def _load(self) -> None:
        if self.settings is None:
            self.default_hidden and self._apply_current_state()
            return
        raw = self.settings.value(self._storage_key(), "")
        if not raw:
            self._apply_current_state()
            return
        try:
            data = json.loads(str(raw))
        except (TypeError, ValueError):
            data = {}
        order = [k for k in (data.get("order") or []) if k in self.key_to_index]
        for key in self.keys:
            if key not in order:
                order.append(key)
        if self.pinned_key in order:
            order.remove(self.pinned_key)
            order.insert(0, self.pinned_key)
        hidden = {k for k in (data.get("hidden") or []) if k in self.key_to_index}
        widths = {k: int(v) for k, v in (data.get("widths") or {}).items()
                  if k in self.key_to_index and str(v).isdigit()}
        self._order = order
        self._hidden = hidden
        self._widths = {**self.default_widths, **widths}
        self._apply_current_state()

    def _apply_current_state(self) -> None:
        self._updating = True
        try:
            for desired_visual, key in enumerate(self._order):
                logical = self.key_to_index[key]
                current_visual = self.header.visualIndex(logical)
                if current_visual != desired_visual:
                    self.header.moveSection(current_visual, desired_visual)
            visible_keys = [k for k in self._order if k not in self._hidden]
            if not visible_keys:
                # never leave an empty table
                first = self.pinned_key or self.keys[0]
                self._hidden.discard(first)
            for idx, key in enumerate(self.keys):
                self.view.setColumnHidden(idx, key in self._hidden)
                if key in self._widths:
                    self.view.setColumnWidth(idx, max(40, int(self._widths[key])))
            for key, act in getattr(self, "_actions", {}).items():
                act.setChecked(key not in self._hidden)
        finally:
            self._updating = False
        self._refresh_frozen()

    def _save(self) -> None:
        if self.settings is None:
            return
        widths = {}
        order = []
        for visual in range(self.header.count()):
            logical = self.header.logicalIndex(visual)
            key = self.index_to_key.get(logical)
            if key is not None:
                order.append(key)
                widths[key] = int(self.view.columnWidth(logical))
        self._order = order
        self._widths.update(widths)
        data = {
            "order": order,
            "hidden": sorted(self._hidden),
            "widths": {k: self._widths.get(k) for k in order},
        }
        self.settings.setValue(self._storage_key(), json.dumps(data))
        try:
            self.settings.sync()
        except Exception:  # noqa: BLE001
            pass

    # -- signals --------------------------------------------------------
    def _on_section_resized(self, logical: int, _old: int, new: int) -> None:
        if self._updating:
            return
        key = self.index_to_key.get(logical)
        if key is not None and new > 0:
            self._widths[key] = int(new)
        if logical == self.key_to_index.get(self.pinned_key):
            self._refresh_frozen()
        self._save()

    def _on_section_moved(self, logical: int, _old_visual: int, _new_visual: int) -> None:
        if self._updating:
            return
        if self.pinned_key is not None:
            pinned_idx = self.key_to_index[self.pinned_key]
            if self.header.visualIndex(pinned_idx) != 0:
                self._updating = True
                try:
                    self.header.moveSection(self.header.visualIndex(pinned_idx), 0)
                finally:
                    self._updating = False
        self._save()

    def _refresh_frozen(self) -> None:
        frozen = getattr(self.view, "_suite_frozen", None)
        if frozen is not None:
            try:
                frozen.refresh()
            except RuntimeError:
                pass


# ── sticky / frozen first column ─────────────────────────────────────
class _FrozenFirstColumn(QObject):
    """Overlay a single-column QTableView over the first column of *view*."""

    def __init__(self, view: QTableView, sticky_key: str | None = None):
        super().__init__(view)
        self.view = view
        self.sticky_key = sticky_key
        self._syncing = False
        self._updating_scroll = False
        self.frozen = QTableView(view)
        self.frozen.setObjectName("frozenFirstColumn")
        self.frozen.setFrameShape(QFrame.Shape.NoFrame)
        self.frozen.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.frozen.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.frozen.setSelectionMode(view.selectionMode())
        self.frozen.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.frozen.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.frozen.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.frozen.setHorizontalScrollMode(view.horizontalScrollMode())
        self.frozen.setVerticalScrollMode(view.verticalScrollMode())
        self.frozen.setShowGrid(False)
        self.frozen.setFrameShape(QFrame.Shape.NoFrame)
        self.frozen.setContentsMargins(0, 0, 0, 0)
        self.frozen.setStyleSheet(
            "QTableView#frozenFirstColumn { border: 0; padding: 0; margin: 0; }")
        self.frozen.verticalHeader().hide()
        self.frozen.horizontalHeader().setStretchLastSection(False)
        self.frozen.horizontalHeader().setSectionsMovable(False)
        self.frozen.horizontalHeader().setSectionsClickable(True)
        self.frozen.setModel(view.model())
        self.frozen.setSelectionModel(view.selectionModel())
        self.frozen.setFont(view.font())
        if view.verticalHeader() is not None:
            self.frozen.verticalHeader().setDefaultSectionSize(
                view.verticalHeader().defaultSectionSize())

        self._logical = self._resolve_sticky_index()
        self._configure_columns()

        # sync scroll, rows, width and forwarded signals
        view.verticalScrollBar().valueChanged.connect(self._sync_vscroll_to_frozen)
        self.frozen.verticalScrollBar().valueChanged.connect(self._sync_vscroll_to_main)
        view.horizontalScrollBar().valueChanged.connect(
            lambda _value: self.refresh())
        view.horizontalScrollBar().rangeChanged.connect(
            lambda _min, _max: self.refresh())
        view.horizontalHeader().sectionResized.connect(self._on_header_resized)
        view.verticalHeader().sectionResized.connect(self._on_row_resized)
        view.model().modelReset.connect(self._on_model_reset)
        self.frozen.clicked.connect(lambda idx: view.clicked.emit(idx))
        self.frozen.doubleClicked.connect(lambda idx: view.doubleClicked.emit(idx))
        self.frozen.horizontalHeader().sectionClicked.connect(
            lambda _idx: view.horizontalHeader().sectionClicked.emit(self._logical))
        view.installEventFilter(self)
        self.refresh()

    def _resolve_sticky_index(self) -> int:
        header = self.view.horizontalHeader()
        if self.sticky_key:
            controller = getattr(self.view, "_suite_columns", None)
            if controller is not None and self.sticky_key in controller.key_to_index:
                return controller.key_to_index[self.sticky_key]
        return header.logicalIndex(0) if header.count() else 0

    def _configure_columns(self) -> None:
        model = self.view.model()
        if model is None:
            return
        for idx in range(model.columnCount()):
            self.frozen.setColumnHidden(idx, idx != self._logical)
        self.frozen.horizontalHeader().setSectionResizeMode(
            self._logical, QHeaderView.ResizeMode.Fixed)
        self.frozen.horizontalHeader().setFixedHeight(
            self.view.horizontalHeader().height())

    def key(self) -> str | None:
        controller = getattr(self.view, "_suite_columns", None)
        if controller is not None:
            return controller.index_to_key.get(self._logical)
        return None

    def _sticky_needed(self) -> bool:
        """Only overlay the sticky column once the table scrolls horizontally.

        At scroll offset 0 the real first column is already fully visible in
        the main table; painting a second view over it creates the header/row
        seam and split selection highlight users saw.  The overlay activates
        only when the sticky column would scroll out of view.
        """
        try:
            if self.view.isColumnHidden(self._logical):
                return False
            hbar = self.view.horizontalScrollBar()
            return hbar.value() > 0
        except RuntimeError:
            return False

    def refresh(self) -> None:
        try:
            hidden = self.view.isColumnHidden(self._logical)
            visible = (not hidden and self.view.isVisible()
                       and self._sticky_needed())
            self.frozen.setVisible(visible)
            if not visible:
                return
            self._configure_columns()
            self._sync_widths_and_geometry()
            self._sync_rows()
        except RuntimeError:
            pass

    def _sync_widths_and_geometry(self) -> None:
        header = self.view.horizontalHeader()
        width = max(30, self.view.columnWidth(self._logical))
        self.frozen.horizontalHeader().setFixedHeight(header.height())
        self.frozen.setColumnWidth(self._logical, max(20, width))
        vp = self.view.viewport().geometry()
        hdr = header.geometry()
        x = vp.x()
        y = hdr.y()
        total_h = hdr.height() + vp.height()
        self.frozen.setGeometry(QRect(x, y, width, total_h))
        self.frozen.raise_()

    def _sync_rows(self) -> None:
        rows = self.view.model().rowCount() if self.view.model() else 0
        main_vh = self.view.verticalHeader()
        frz_vh = self.frozen.verticalHeader()
        if frz_vh.defaultSectionSize() != main_vh.defaultSectionSize():
            frz_vh.setDefaultSectionSize(main_vh.defaultSectionSize())
        for r in range(rows):
            h = main_vh.sectionSize(r)
            if h and frz_vh.sectionSize(r) != h:
                frz_vh.resizeSection(r, h)

    def _on_header_resized(self, logical: int, _old: int, _new: int) -> None:
        if logical == self._logical:
            self._sync_widths_and_geometry()
        elif logical == self.view.horizontalHeader().logicalIndex(0):
            # the visible column behind the frozen overlay changed width
            self._sync_widths_and_geometry()

    def _on_row_resized(self, row: int, _old: int, new: int) -> None:
        try:
            self.frozen.verticalHeader().resizeSection(row, new)
        except RuntimeError:
            pass

    def _on_model_reset(self) -> None:
        QTimer.singleShot(0, self._after_reset)

    def _after_reset(self) -> None:
        try:
            self.refresh()
        except RuntimeError:
            pass

    def _sync_vscroll_to_frozen(self, value: int) -> None:
        if self._updating_scroll:
            return
        self._updating_scroll = True
        try:
            self.frozen.verticalScrollBar().setValue(value)
        finally:
            self._updating_scroll = False

    def _sync_vscroll_to_main(self, value: int) -> None:
        if self._updating_scroll:
            return
        self._updating_scroll = True
        try:
            self.view.verticalScrollBar().setValue(value)
        finally:
            self._updating_scroll = False

    def eventFilter(self, obj, event):  # noqa: N802 - Qt naming
        if obj is self.view and event.type() in (
                QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest):
            try:
                self.refresh()
            except RuntimeError:
                return False
        return False


def enable_frozen_first_column(view: QTableView,
                               sticky_key: str | None = None) -> _FrozenFirstColumn:
    """Create/refresh the sticky first column overlay for *view*."""
    existing = getattr(view, "_suite_frozen", None)
    if existing is not None:
        try:
            existing.sticky_key = sticky_key
            existing.refresh()
            return existing
        except RuntimeError:
            pass
    ctl = _FrozenFirstColumn(view, sticky_key=sticky_key)
    view._suite_frozen = ctl
    return ctl


# ── copy cell / row / selection ───────────────────────────────────────
def _visible_logical_columns(view: QTableView) -> list[int]:
    header = view.horizontalHeader()
    count = view.model().columnCount() if view.model() is not None else 0
    result: list[int] = []
    for visual in range(header.count()):
        logical = header.logicalIndex(visual)
        if 0 <= logical < count and not view.isColumnHidden(logical):
            result.append(logical)
    if not result:
        result = list(range(count))
    return result


def _clean_tsv(value) -> str:
    text = str(value if value is not None else "")
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")


def _display(view: QTableView, row: int, col: int) -> str:
    model = view.model()
    if model is None or row < 0 or row >= model.rowCount():
        return ""
    return _clean_tsv(model.data(model.index(row, col), Qt.ItemDataRole.DisplayRole))


def copy_cell(view: QTableView, index=None) -> str:
    """Return/copy one cell's display text."""
    idx = index if index is not None else view.currentIndex()
    if idx is None or not idx.isValid():
        return ""
    text = _clean_tsv(idx.data(Qt.ItemDataRole.DisplayRole))
    if text:
        QApplication.clipboard().setText(text)
    return text


def row_tsv(view: QTableView, row: int | None = None) -> str:
    """Return a row's visible columns as TSV (copying to clipboard)."""
    idx = view.currentIndex()
    row = idx.row() if row is None and idx.isValid() else (
        0 if row is None else int(row))
    if row < 0:
        return ""
    cols = _visible_logical_columns(view)
    text = "\t".join(_display(view, row, col) for col in cols)
    QApplication.clipboard().setText(text)
    return text


def selection_tsv(view: QTableView, copy: bool = True) -> str:
    """Return selected cells as TSV, preserving row/visible-column order."""
    model = view.model()
    if model is None:
        return ""
    sel = view.selectionModel()
    indexes = sel.selectedIndexes() if sel is not None else []
    if not indexes:
        idx = view.currentIndex()
        if not idx.isValid():
            return ""
        text = _clean_tsv(idx.data(Qt.ItemDataRole.DisplayRole))
        if copy and text:
            QApplication.clipboard().setText(text)
        return text
    visible = _visible_logical_columns(view)
    visual_order = {}
    header = view.horizontalHeader()
    for visual in range(header.count()):
        visual_order[header.logicalIndex(visual)] = visual
    by_row: dict[int, set[int]] = {}
    for idx in indexes:
        if view.isColumnHidden(idx.column()):
            continue
        by_row.setdefault(idx.row(), set()).add(idx.column())
    if not by_row:
        return ""
    lines = []
    for row in sorted(by_row):
        cols = sorted(by_row[row], key=lambda c: visual_order.get(c, c))
        # For a full-row selection, emit all visible columns in visual order.
        if set(visible).issubset(by_row[row]):
            cols = visible
        lines.append("\t".join(_display(view, row, col) for col in cols))
    text = "\n".join(lines)
    if copy and text:
        QApplication.clipboard().setText(text)
    return text


def copy_row(view: QTableView, row: int | None = None) -> str:
    return row_tsv(view, row)


def copy_selection(view: QTableView) -> str:
    return selection_tsv(view, copy=True)


class _CopyFilter(QObject):
    def __init__(self, view: QTableView, label: str = "cell"):
        super().__init__(view)
        self.view = view
        self.label = label

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.view and event.type() == QEvent.Type.KeyPress:
            if (event.key() == Qt.Key.Key_C
                    and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                copy_selection(self.view)
                return True
        return False


def install_table_copy(view: QTableView, cell_label: str = "cell",
                       include_headers: bool = False,
                       extra_actions=None,
                       select_on_context_menu: bool = False) -> _CopyFilter:
    """Attach Ctrl+C, Copy shortcut and a right-click copy menu to *view*.

    ``extra_actions`` may be a list/callable returning ``(label, callback)``
    or ``(label, callback, enabled)`` tuples appended after the copy actions.
    ``select_on_context_menu`` selects the row under the cursor before the
    menu opens so row actions target what the user right-clicked.
    """
    filt = _CopyFilter(view, label=cell_label)
    view.installEventFilter(filt)
    view._suite_copy_filter = filt
    view._suite_copy_label = cell_label

    shortcut = QShortcut(QKeySequence.StandardKey.Copy, view)
    shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
    shortcut.activated.connect(lambda: copy_selection(view))
    view._suite_copy_shortcut = shortcut

    def _on_context_menu(pos: QPoint) -> None:
        index = view.indexAt(pos)
        sel = view.selectionModel()
        if (select_on_context_menu and index.isValid() and sel is not None):
            selected_rows = {idx.row() for idx in sel.selectedRows()}
            if index.row() not in selected_rows:
                view.selectRow(index.row())
        menu = QMenu(view)
        copy_cell_act = menu.addAction(f"Copy {cell_label}")
        copy_cell_act.setEnabled(index.isValid())
        copy_row_act = menu.addAction("Copy row as TSV")
        copy_row_act.setEnabled(index.isValid())
        copy_sel_act = menu.addAction("Copy selection as TSV")
        sel = view.selectionModel()
        copy_sel_act.setEnabled(bool(sel and sel.selectedIndexes()))
        extra_items = []
        resolved_extra = (extra_actions() if callable(extra_actions)
                          else extra_actions) or []
        if resolved_extra:
            menu.addSeparator()
            for item in resolved_extra:
                if len(item) >= 3:
                    label_text, callback, enabled = item[0], item[1], bool(item[2])
                else:
                    label_text, callback = item[0], item[1]
                    enabled = bool(sel and sel.selectedRows())
                action = menu.addAction(str(label_text))
                action.setEnabled(enabled)
                extra_items.append((action, callback))
        chosen = menu.exec(view.viewport().mapToGlobal(pos))
        if chosen is copy_cell_act and index.isValid():
            copy_cell(view, index)
        elif chosen is copy_row_act and index.isValid():
            copy_row(view, index.row())
        elif chosen is copy_sel_act:
            copy_selection(view)
        else:
            for action, callback in extra_items:
                if chosen is action:
                    callback()
                    break

    view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    view.customContextMenuRequested.connect(_on_context_menu)
    view._suite_context_handler = _on_context_menu
    return filt


__all__ = [
    "notify", "ColumnController", "enable_frozen_first_column",
    "install_table_copy", "copy_cell", "copy_row", "copy_selection",
    "selection_tsv", "row_tsv",
]
