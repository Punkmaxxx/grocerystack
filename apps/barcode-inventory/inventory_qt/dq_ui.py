"""PySide6 Data quality & enrichment UI for Barcode Inventory.

Port of the upstream Tk ``data_quality_ui.py`` dialog.  Reports are read-only
for duplicates/GS1; guided actions require explicit user actions (open product,
choose keeper, preview enrichment before applying, move aisle, or explicit
confirmed duplicate removal).  Nothing is auto-deleted or auto-overwritten.

The pure analysis/enrichment helpers come straight from the untouched upstream
``data_quality`` module (via :mod:`bridge`), so desktop and web rules stay in
sync.  External lookups and modal prompts are injectable so tests never touch
the network or block on ``exec()``.
"""
from __future__ import annotations

from typing import Callable, Iterable

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from suiteqt.dialogs import BaseDialog
from suiteqt.models import (
    Column,
    ListTableModel,
    autosize_columns,
    configure_table_view,
)
from suiteqt.widgets import button, label, table_card
from suiteqt.workers import start_worker

from bridge import dq, idb


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------
def app_db_slug(label: str) -> str:
    """Slug for a database label using the upstream registry rules."""
    return idb.slugify(label)


def _labels_for(app) -> dict[str, str]:
    labels: dict[str, str] = {}
    try:
        for lbl in sorted(app.registry.list_labels(), key=str.casefold):
            labels[app_db_slug(lbl)] = lbl
    except Exception:
        pass
    cur = getattr(app, "label", "")
    if cur:
        labels.setdefault(app_db_slug(cur), cur)
    return labels


def _row_slug(row: dict) -> str:
    return str(row.get("db_slug") or row.get("_db_slug") or "").strip()


def gs1_verified_url(code) -> str:
    """Public GS1 Verified URL helper (mirrors upstream inventory_db)."""
    return idb.gs1_verified_url(code)


def default_external_lookup(code: str):
    """Default external lookup wrapper.

    Imports/calls the upstream lookup chain only when actually invoked, so
    constructing the dialog or running cross-aisle previews never touches it.
    """
    from bridge import idb as _idb
    return _idb.lookup_chain(code)


def normalize_lookup_result(result) -> tuple[dict, list[str], bool, str]:
    """Normalize an injectable ``external_lookup(code)`` result.

    Accepts the upstream ``(info, hits, had_error)`` tuple (``had_error`` may
    be a bool or an error string), a 2-tuple ``(info, hits)``, or a dict.
    Returns ``(info, hits, had_error, error_text)``.
    """
    if result is None:
        return {}, [], False, ""
    if isinstance(result, dict):
        raw = dict(result)
        err = raw.pop("error", None)
        had = bool(raw.pop("had_error", False) or err)
        if isinstance(raw.get("info"), dict):
            info = dict(raw.pop("info"))
            hits = list(raw.get("hits") or [])
        else:
            info = raw
            hits = []
        return info, hits, had, str(err or "")
    if isinstance(result, (tuple, list)):
        info = dict(result[0]) if len(result) > 0 and isinstance(result[0], dict) else {}
        hits = list(result[1]) if len(result) > 1 and result[1] else []
        third = result[2] if len(result) > 2 else False
        if isinstance(third, str):
            had_error = bool(third.strip())
            err = third.strip()
        else:
            had_error = bool(third)
            err = ""
        if len(result) > 3 and isinstance(result[3], str) and result[3].strip():
            err = result[3].strip()
            had_error = had_error or bool(third)
        return info, hits, had_error, err
    return {}, [], True, f"unexpected lookup result: {type(result).__name__}"


def _allowed_categories_for(owner, app) -> list[str]:
    for src in (owner, app):
        if src is None:
            continue
        cats = getattr(src, "allowed_categories", None)
        try:
            if callable(cats):
                return list(cats())
            if isinstance(cats, (list, tuple, set)):
                return list(cats)
        except Exception:
            pass
        reg = getattr(src, "category_reg", None)
        try:
            fn = getattr(reg, "list_categories", None)
            if callable(fn):
                return list(fn())
        except Exception:
            pass
    return []


# ---------------------------------------------------------------------------
# Column specs
# ---------------------------------------------------------------------------
def _dup_columns() -> list[Column]:
    return [
        Column("upc", "UPC", 120, display=lambda r: r.get("upc") or ""),
        Column("db", "Database", 110, display=lambda r: r.get("db_label") or ""),
        Column("title", "Product", 220, display=lambda r: r.get("title") or ""),
        Column("qty", "Qty", 45, align="center",
               display=lambda r: str(int(r.get("quantity_on_hand") or 0))),
        Column("vendor", "Vendor", 100, display=lambda r: r.get("vendor") or ""),
        Column("cost", "Cost", 60,
               display=lambda r: "" if r.get("cost") is None else str(r.get("cost"))),
        Column("category", "Category", 90, display=lambda r: r.get("category") or ""),
        Column("keeper", "Keeper", 70, display=lambda r: r.get("keeper_text") or ""),
    ]


def _missing_columns() -> list[Column]:
    return [
        Column("db", "Database", 110, display=lambda r: r.get("db_label") or ""),
        Column("upc", "UPC", 120, display=lambda r: r.get("upc") or ""),
        Column("title", "Product", 230, display=lambda r: r.get("title") or ""),
        Column("missing", "Missing", 130, display=lambda r: r.get("missing_text") or ""),
        Column("vendor", "Vendor", 100, display=lambda r: r.get("vendor") or ""),
        Column("cost", "Cost", 60,
               display=lambda r: "" if r.get("cost") is None else str(r.get("cost"))),
        Column("category", "Category", 90, display=lambda r: r.get("category") or ""),
        Column("qty", "Qty", 45, align="center",
               display=lambda r: str(int(r.get("quantity_on_hand") or 0))),
    ]


def _gs1_columns() -> list[Column]:
    return [
        Column("db", "Database", 120, display=lambda r: r.get("db_label") or ""),
        Column("upc", "UPC / PLU", 140, display=lambda r: r.get("upc") or ""),
        Column("title", "Product", 280, display=lambda r: r.get("title") or ""),
        Column("issue", "Issue", 260, display=lambda r: r.get("issue_text") or ""),
        Column("expected", "Expected check digit", 120,
               display=lambda r: r.get("expected_text") or ""),
    ]


def _preview_columns() -> list[Column]:
    return [
        Column("db", "Database", 110, display=lambda r: r.get("db_label") or ""),
        Column("upc", "UPC", 120, display=lambda r: r.get("upc") or ""),
        Column("title", "Product", 240, display=lambda r: r.get("title") or ""),
        Column("fills", "Would fill", 360, display=lambda r: r.get("fills") or ""),
        Column("source", "Source", 140, display=lambda r: r.get("source") or ""),
    ]


def apply_proposals_fallback(app, proposals, allowed_categories=None) -> dict:
    """Apply proposals directly when the app has no apply helper.

    Mirrors upstream scanner_app.apply_data_quality_proposals: rechecks every
    target row with ``dq.recheck_proposal`` (never overwrites existing values),
    writes via ``InventoryDB.update_fields`` (history kept), logs and refreshes
    the current database.
    """
    applied_rows = 0
    applied_fields = 0
    skipped = 0
    errors: list[str] = []
    handles: dict[str, tuple] = {}
    registry = getattr(app, "registry", None)
    labels = list(sorted(registry.list_labels(), key=str.casefold)) if registry is not None else []
    current_slug = app_db_slug(getattr(app, "label", "") or "")
    current_dirty = False
    try:
        for prop in proposals or []:
            slug = str(prop.get("db_slug") or prop.get("_db_slug") or "").strip()
            upc = str(prop.get("upc") or "").strip()
            if not slug or not upc:
                skipped += 1
                continue
            if slug in handles:
                db, is_current = handles[slug]
            else:
                if slug == current_slug:
                    db, is_current = app.db, True
                else:
                    label_txt = next((lbl for lbl in labels if app_db_slug(lbl) == slug),
                                     idb.display_label(slug))
                    if registry is None or not registry.exists(label_txt):
                        errors.append(f"{slug}: database not found")
                        skipped += 1
                        continue
                    db, is_current = registry.open(label_txt), False
                handles[slug] = (db, is_current)
            row = db.get(upc)
            if row is None:
                skipped += 1
                continue
            fields = dq.recheck_proposal(
                row, prop.get("fields") or prop.get("fields_to_fill") or {},
                allowed_categories)
            if not fields:
                skipped += 1
                continue
            before = {k: row.get(k) for k in fields}
            try:
                updated = db.update_fields(upc, fields, base_fields=before)
                if updated is None:
                    skipped += 1
                    continue
                if (not is_current) and getattr(app, "cloud_agent", None) is not None:
                    try:
                        app.cloud_agent.enqueue_edit(slug, upc, fields, base_fields=before)
                    except Exception as exc:
                        errors.append(f"{upc}: queued cloud edit failed: {exc}")
                applied_rows += 1
                applied_fields += len(fields)
                if is_current:
                    current_dirty = True
            except Exception as exc:
                errors.append(f"{upc}: {exc}")
    finally:
        for _slug, (db, is_current) in handles.items():
            if not is_current:
                try:
                    db.close()
                except Exception:
                    pass
    if applied_rows:
        log = getattr(app, "_log", None)
        if callable(log):
            try:
                log(f"Data quality enrichment: filled {applied_fields} empty field(s) on "
                    f"{applied_rows} product(s); skipped {skipped} existing/stale row(s).")
            except Exception:
                pass
    if current_dirty:
        refresh = getattr(app, "refresh_list", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass
    return {"applied_rows": applied_rows, "applied_fields": applied_fields,
            "skipped": skipped, "errors": errors}


# ---------------------------------------------------------------------------
# Small modal pickers (only used by the UI path; injectable for tests)
# ---------------------------------------------------------------------------
class _ChoiceDialog(BaseDialog):
    """Combobox picker used for move-to-aisle actions."""

    def __init__(self, parent, title: str, prompt: str, choices: list[str]):
        super().__init__(parent, title)
        self.setModal(True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(8)
        outer.addWidget(label(prompt, "bigPrompt", wrap=True))
        self.combo = QComboBox()
        self.combo.addItems(list(choices))
        outer.addWidget(self.combo)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel_btn = button("Cancel", self.reject)
        self.ok_btn = button("Move", self._choose, "primary")
        row.addWidget(self.cancel_btn)
        row.addWidget(self.ok_btn)
        outer.addLayout(row)

    def _choose(self) -> None:
        text = self.combo.currentText()
        if text:
            self.result = text
            self.accept()
        else:
            self.reject()


# ---------------------------------------------------------------------------
# Main report dialog
# ---------------------------------------------------------------------------
class DataQualityDialog(QDialog):
    """Notebook report: Duplicates / Missing fields / GS1 / guided actions."""

    def __init__(self, app, parent=None, *, confirm=None, choose=None, notify=None,
                 external_lookup=None, url_opener=None):
        super().__init__(parent)
        self.app = app
        self.confirm_fn = confirm
        self.choose_fn = choose
        self.notify_fn = notify
        self.external_lookup = external_lookup
        self.url_opener = url_opener
        self.messages: list[dict] = []
        self.last_message: dict | None = None
        self.setWindowTitle("Inventory Data Quality")
        self.setModal(False)
        self.resize(1120, 720)
        self.setMinimumSize(900, 560)

        self.rows: list[dict] = []
        self.analysis: dict = {}
        self.keepers: dict[str, str] = {}
        self._dup_rows: list[dict] = []
        self._missing_rows: list[dict] = []
        self._invalid_rows: list[dict] = []
        self._enrich_dialog: "EnrichPreviewDialog | None" = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(6)

        header = QHBoxLayout()
        outer.addLayout(header)
        header.addWidget(label("Data quality & enrichment", "dialogTitle"))
        self.summary_label = label("Loading…", "muted", wrap=True)
        header.addWidget(self.summary_label, 1)
        self.refresh_btn = button("Refresh report", self.reload_report)
        header.addWidget(self.refresh_btn)
        self.enrich_btn = button("Bulk enrichment…", lambda: self.open_enrichment())
        header.addWidget(self.enrich_btn)
        self.close_btn = button("Close", self.close)
        header.addWidget(self.close_btn)

        search_row = QHBoxLayout()
        outer.addLayout(search_row)
        search_row.addWidget(label("Filter (UPC, product, brand, database):"))
        self.search_entry = QLineEdit()
        self.search_entry.setMinimumWidth(360)
        self.search_entry.textChanged.connect(lambda _t: self._refresh_reports())
        search_row.addWidget(self.search_entry)
        search_row.addWidget(label(
            "Reports are read-only · enrichment never overwrites existing values",
            "muted"))
        search_row.addStretch(1)

        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        self.dup_tab = QWidget()
        self.missing_tab = QWidget()
        self.gs1_tab = QWidget()
        self.tabs.addTab(self.dup_tab, "Duplicates")
        self.tabs.addTab(self.missing_tab, "Missing fields")
        self.tabs.addTab(self.gs1_tab, "GS1 validation")
        self._build_duplicates_tab()
        self._build_missing_tab()
        self._build_gs1_tab()
        self.reload_report()

    # ------------------------------------------------------------------ data
    @property
    def allowed_categories(self) -> list[str]:
        try:
            return list(self.app.category_reg.list_categories())
        except Exception:
            return []

    def _log(self, msg: str) -> None:
        fn = getattr(self.app, "_log", None)
        if callable(fn):
            try:
                fn(msg)
            except Exception:
                pass

    def _notify(self, title: str, text: str, *, kind: str = "info",
                status: QLabel | None = None) -> dict:
        msg = {"kind": kind, "title": title, "text": text}
        self.messages.append(msg)
        self.last_message = msg
        if status is not None:
            try:
                status.setText(text)
            except Exception:
                pass
        callback = None
        for name in ("notify_fn", "notify_callback", "notify"):
            fn = getattr(self, name, None)
            if callable(fn):
                callback = fn
                break
        if callback is not None:
            try:
                callback(title, text)
            except TypeError:
                try:
                    callback(text)
                except Exception:
                    pass
            except Exception:
                pass
        return msg

    def _collect_rows(self) -> list[dict]:
        app = self.app
        raw = None
        fn = getattr(app, "collect_all_database_rows", None)
        if not callable(fn):
            fn = getattr(app, "data_quality_rows", None)
        if callable(fn):
            try:
                raw = fn()
            except Exception:
                raw = None
        if not isinstance(raw, (list, tuple)):
            raw = []
        return [dict(r) for r in raw]

    def reload_report(self) -> dict:
        self.rows = self._collect_rows()
        labels = _labels_for(self.app)
        for r in self.rows:
            slug = r.get("db_slug") or r.get("_db_slug") or ""
            r["db_slug"] = slug
            r["db_label"] = r.get("db_label") or r.get("_db_label") or labels.get(slug, slug)
        self.analysis = dq.analyze_products(self.rows, labels)
        s = self.analysis["summary"]
        self.summary_label.setText(
            f"{s['products']} products in {s['databases']} databases · "
            f"{s['duplicate_groups']} duplicate UPC group(s) ({s['duplicate_rows']} rows) · "
            f"missing vendor {s['missing']['vendor']}, cost {s['missing']['cost']}, "
            f"category {s['missing']['category']} · invalid GS1 {s['invalid_gtins']}")
        self._refresh_reports()
        return self.analysis

    def _matches_query(self, compact_or_rows) -> bool:
        q = self.search_entry.text().strip().lower()
        if not q:
            return True
        if isinstance(compact_or_rows, dict):
            values = compact_or_rows.values()
        else:
            values = compact_or_rows
        return any(q in str(v or "").lower() for v in values)

    def _refresh_reports(self) -> None:
        self._populate_duplicates()
        self._populate_missing()
        self._populate_gs1()

    def set_search_query(self, text: str) -> None:
        self.search_entry.setText(text or "")

    # ------------------------------------------------------------ duplicates
    def _build_duplicates_tab(self):
        layout = QVBoxLayout(self.dup_tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(label(
            "Same UPC in multiple aisle databases. Choose a keeper, preview filling empty "
            "fields from the keeper, move rows to another aisle, or select one or more "
            "duplicates and explicitly remove them (confirmation required; recorded in Undo "
            "history). The default keeper prefers the aisle database over Default. Nothing is "
            "deleted automatically.", "muted", wrap=True))

        self.dup_columns = _dup_columns()
        self.dup_model = ListTableModel(self.dup_columns, [], row_key="iid")
        self.dup_table = QTableView()
        configure_table_view(self.dup_table, self.dup_model, select_rows=True, single=False)
        autosize_columns(self.dup_table, self.dup_columns, stretch_key="title")
        self.dup_table.selectionModel().selectionChanged.connect(
            lambda *_a: self._update_dup_buttons())
        layout.addWidget(table_card(self.dup_table), 1)

        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.dup_open_btn = button("Open product", self.open_selected_duplicate)
        self.dup_keeper_btn = button("Set keeper", self.set_selected_keeper)
        self.dup_fill_btn = button("Fill blank fields from keeper…", self.fill_from_keeper)
        self.dup_move_btn = button("Move to aisle…", self.move_selected_duplicate_ui)
        self.dup_delete_btn = button("Remove selected duplicates…", self.remove_selected_duplicate)
        self.dup_delete_btn.setToolTip("Select one or more duplicate rows (Ctrl/Shift-click), then remove them after confirmation.")
        for b in (self.dup_open_btn, self.dup_keeper_btn, self.dup_fill_btn,
                  self.dup_move_btn, self.dup_delete_btn):
            actions.addWidget(b)
        self.dup_status = label("", "muted")
        actions.addWidget(self.dup_status)
        actions.addStretch(1)
        self._update_dup_buttons()

    def _populate_duplicates(self):
        query = self.search_entry.text().strip().lower()
        entries: list[dict] = []
        display_rows: list[dict] = []
        for gi, group in enumerate(self.analysis.get("duplicates") or []):
            group_text = f"{group['upc']} {' '.join(str(r.get('title') or '') for r in group['rows'])}"
            if query and query not in group_text.lower() and not any(
                    query in str(r.get(k) or "").lower()
                    for r in group["rows"]
                    for k in ("db_label", "title", "brand", "upc", "vendor", "category")):
                continue
            keeper = (self.keepers.get(group["upc"])
                      or group.get("keeper_slug") or group["rows"][0]["db_slug"])
            for ri, row in enumerate(group["rows"]):
                if query and not self._matches_query([
                        row.get(k) for k in ("upc", "db_label", "title", "brand", "vendor", "category")
                ]) and query not in group_text.lower():
                    continue
                iid = f"dup:{gi}:{ri}"
                is_keeper = row["db_slug"] == keeper
                entries.append({"iid": iid, "group": group, "row": row, "is_keeper": is_keeper})
                display_rows.append({
                    "iid": iid,
                    "upc": row.get("upc") or "",
                    "db_label": row.get("db_label") or "",
                    "title": row.get("title") or "",
                    "quantity_on_hand": row.get("quantity_on_hand") or 0,
                    "vendor": row.get("vendor") or "",
                    "cost": row.get("cost"),
                    "category": row.get("category") or "",
                    "keeper_text": "★ keeper" if is_keeper else "",
                })
        self._dup_rows = entries
        self.dup_model.set_rows(display_rows)
        self.dup_status.setText(f"{len(self.analysis.get('duplicates') or [])} duplicate group(s)")
        self._update_dup_buttons()

    def _selected_dup_entries(self) -> list[dict]:
        sel = self.dup_table.selectionModel()
        if sel is None:
            return []
        rows = sorted(sel.selectedRows(), key=lambda i: i.row())
        return [self._dup_rows[i.row()] for i in rows
                if 0 <= i.row() < len(self._dup_rows)]

    def _selected_dup_entry(self) -> dict | None:
        entries = self._selected_dup_entries()
        return entries[0] if entries else None

    def _update_dup_buttons(self):
        entries = self._selected_dup_entries()
        one = len(entries) == 1
        any_selected = bool(entries)
        for btn in (self.dup_open_btn, self.dup_keeper_btn, self.dup_fill_btn,
                    self.dup_move_btn):
            btn.setEnabled(one)
        self.dup_delete_btn.setEnabled(any_selected)
        if any_selected and not one:
            self.dup_status.setText(f"{len(entries)} duplicate row(s) selected")
        elif any_selected:
            self.dup_status.setText(f"{len(self.analysis.get('duplicates') or [])} duplicate group(s)")

    def set_selected_keeper(self):
        entry = self._selected_dup_entry()
        if not entry:
            return None
        group = entry["group"]
        keeper_slug = entry["row"]["db_slug"]
        self.keepers[group["upc"]] = keeper_slug
        target_iid = entry["iid"]
        self._populate_duplicates()
        idx = next((i for i, e in enumerate(self._dup_rows) if e["iid"] == target_iid), None)
        if idx is not None:
            self.dup_table.selectRow(idx)
        self.dup_status.setText(f"Keeper for {group['upc']} = {entry['row']['db_label']}")
        return keeper_slug

    def _raw_rows_for_group(self, group: dict):
        group_keys = {(r["db_slug"], r["upc"]) for r in group["rows"]}
        raw_by_key = {dq.make_row_key(r): r for r in self.rows
                      if dq.make_row_key(r) in group_keys}
        return group_keys, raw_by_key

    def fill_from_keeper(self):
        entry = self._selected_dup_entry()
        if not entry:
            return None
        group = entry["group"]
        dup = group["upc"]
        keeper_slug = (self.keepers.get(dup) or group.get("keeper_slug")
                       or group["rows"][0]["db_slug"])
        group_keys, _raw = self._raw_rows_for_group(group)
        target_keys = {k for k in group_keys if k[0] != keeper_slug}
        if not target_keys:
            self.dup_status.setText("Select a non-keeper duplicate row to fill.")
            return None
        proposals = dq.build_cross_aisle_preview(
            self.rows, target_keys=target_keys, fields=dq.ENRICH_FIELDS,
            source_slug=keeper_slug, allowed_categories=self.allowed_categories)
        if not proposals:
            self.dup_status.setText(f"No empty fields can be filled from keeper for {dup}.")
            self._notify("Data quality",
                         "No empty fields can be filled from the selected keeper.",
                         status=self.dup_status)
            return None
        return self._open_preview(
            proposals, source="cross-aisle", fields=list(dq.ENRICH_FIELDS),
            target_keys=target_keys, source_slug=keeper_slug,
            title=f"Fill from keeper — {dup}")

    def open_selected_duplicate(self):
        entry = self._selected_dup_entry()
        if not entry:
            return None
        return self.app.open_data_quality_product(
            entry["row"]["db_slug"], entry["row"]["upc"])

    def _ask_confirm(self, title: str, text: str) -> bool:
        fn = None
        for name in ("confirm_fn", "confirm_callback", "confirm"):
            candidate = getattr(self, name, None)
            if callable(candidate):
                fn = candidate
                break
        if fn is not None:
            return bool(fn(title, text))
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(title)
        box.setText(text)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _ask_choose(self, prompt: str, items: list[str],
                    title: str = "Move to aisle") -> str | None:
        fn = None
        for name in ("choose_fn", "choose_callback", "choose"):
            candidate = getattr(self, name, None)
            if callable(candidate):
                fn = candidate
                break
        if fn is not None:
            choice = fn(prompt, items)
            return str(choice) if choice else None
        dlg = _ChoiceDialog(self, title, prompt, items)
        if dlg.exec():
            return dlg.result
        return None

    def move_duplicate_to(self, dest_label: str, entry: dict | None = None) -> dict | None:
        entry = entry or self._selected_dup_entry()
        if not entry:
            return None
        row = entry["row"]
        slug = row["db_slug"]
        row_upc = row["upc"]
        dest_slug = app_db_slug(dest_label)
        if dest_slug == slug:
            self._notify("Move to aisle", "Choose a different destination database.",
                         kind="error", status=self.dup_status)
            return None
        labels = list(sorted(self.app.registry.list_labels(), key=str.casefold))
        dest_match = next((lbl for lbl in labels if app_db_slug(lbl) == dest_slug), None)
        if not dest_match or not self.app.registry.exists(dest_match):
            self._notify("Move to aisle",
                         f"Destination database '{dest_label}' was not found.",
                         kind="error", status=self.dup_status)
            return None
        src_is_current = (slug == app_db_slug(self.app.label))
        if src_is_current:
            src_db = self.app.db
        else:
            src_label = next((lbl for lbl in labels if app_db_slug(lbl) == slug),
                             row["db_label"])
            src_db = self.app.registry.open(src_label)
        dest_db = self.app.registry.open(dest_match)
        ok = False
        try:
            before = src_db.get(row_upc)
            idb.move_product_to_database(src_db, dest_db, row_upc)
            agent = getattr(self.app, "cloud_agent", None)
            if agent is not None:
                try:
                    agent.enqueue_move(
                        slug, dest_slug, row_upc,
                        base_rev=int((before or {}).get("rev") or 0))
                except Exception as exc:
                    self._log(f"Queued cloud move failed for {row_upc}: {exc}")
            self._log(
                f"Data quality: moved {row_upc} from '{row['db_label']}' to '{dest_match}'.")
            ok = True
        except Exception as exc:
            self._notify("Move failed", str(exc), kind="error", status=self.dup_status)
            self._log(f"Data quality move failed for {row_upc}: {exc}")
        finally:
            try:
                dest_db.close()
            except Exception:
                pass
            if not src_is_current:
                try:
                    src_db.close()
                except Exception:
                    pass
        if not ok:
            return None
        if src_is_current:
            refresh = getattr(self.app, "refresh_list", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    pass
        self.reload_report()
        return {"ok": True, "upc": row_upc, "from": slug, "to": dest_slug}

    def move_selected_duplicate_ui(self):
        entry = self._selected_dup_entry()
        if not entry:
            return None
        row = entry["row"]
        labels = [lbl for lbl in sorted(self.app.registry.list_labels(), key=str.casefold)
                  if app_db_slug(lbl) != row["db_slug"] and self.app.registry.exists(lbl)]
        if not labels:
            self._notify("Move to aisle", "No other aisle database is available.",
                         kind="info", status=self.dup_status)
            return None
        dest = self._ask_choose(
            f"Move {row['upc']} ({row['title']}) from '{row['db_label']}' to:",
            labels, title="Move duplicate to another aisle database")
        if not dest:
            return None
        return self.move_duplicate_to(dest, entry=entry)

    def _delete_dup_entry(self, entry: dict) -> dict | None:
        """Delete one duplicate row (current or other DB) and queue cloud sync."""
        row = entry["row"]
        slug = row["db_slug"]
        upc = row["upc"]
        labels = list(sorted(self.app.registry.list_labels(), key=str.casefold))
        src_is_current = (slug == app_db_slug(self.app.label))
        if src_is_current:
            src_db = self.app.db
        else:
            src_label = next((lbl for lbl in labels if app_db_slug(lbl) == slug),
                             row["db_label"])
            src_db = self.app.registry.open(src_label)
        missing_before = False
        try:
            before = src_db.get(upc)
            if before is None:
                missing_before = True
            else:
                src_db.delete(upc)
                if not src_is_current:
                    agent = getattr(self.app, "cloud_agent", None)
                    if agent is not None:
                        try:
                            agent.enqueue_delete(slug, upc)
                        except Exception as exc:
                            self._log(f"Queued cloud delete failed for {upc}: {exc}")
                self._log(
                    f"Data quality: removed duplicate {upc} from '{row['db_label']}'.")
        finally:
            if not src_is_current:
                try:
                    src_db.close()
                except Exception:
                    pass
        if missing_before:
            return None
        return {"ok": True, "removed": upc, "db_slug": slug,
                "_src_is_current": src_is_current}

    def remove_duplicate(self, entry: dict | None = None, confirm: bool = True) -> dict | None:
        entry = entry or self._selected_dup_entry()
        if not entry:
            return None
        row = entry["row"]
        upc = row["upc"]
        if confirm:
            ok = self._ask_confirm(
                "Remove duplicate product",
                f"Delete {upc} ({row['title'] or 'unknown'}) from database "
                f"'{row['db_label']}'?\n\n"
                "This is recorded in Undo history (and queued for cloud sync when "
                "configured). Nothing else in this duplicate group is changed.")
            if not ok:
                return None
        res = self._delete_dup_entry(entry)
        if res is None:
            self.reload_report()
            return None
        current_changed = bool(res.pop("_src_is_current", False))
        if current_changed:
            refresh = getattr(self.app, "refresh_list", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    pass
        self.reload_report()
        return res

    def remove_selected_duplicates(self):
        entries = self._selected_dup_entries()
        if not entries:
            return None
        if len(entries) == 1:
            return self.remove_duplicate(entry=entries[0], confirm=True)
        lines = []
        for e in entries[:20]:
            row = e["row"]
            lines.append(f"• {row['upc']} ({row['title'] or 'unknown'}) from '{row['db_label']}'")
        if len(entries) > 20:
            lines.append(f"… and {len(entries) - 20} more")
        ok = self._ask_confirm(
            "Remove duplicate products",
            f"Delete {len(entries)} selected duplicate row(s)?\n\n" + "\n".join(lines) +
            "\n\nEach deletion is recorded in Undo history (and queued for cloud sync "
            "when configured). Other rows in each duplicate group are not changed.")
        if not ok:
            return None
        removed: list[dict] = []
        current_changed = False
        for entry in entries:
            res = self._delete_dup_entry(entry)
            if res is None:
                continue
            if res.pop("_src_is_current", False):
                current_changed = True
            removed.append(res)
        if current_changed:
            refresh = getattr(self.app, "refresh_list", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    pass
        self.reload_report()
        if not removed:
            return None
        return {"ok": True, "removed": [r["removed"] for r in removed],
                "db_slugs": [r["db_slug"] for r in removed], "count": len(removed)}

    def remove_selected_duplicate(self):
        return self.remove_selected_duplicates()

    # ---------------------------------------------------------- missing fields
    def _build_missing_tab(self):
        layout = QVBoxLayout(self.missing_tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        top = QHBoxLayout()
        layout.addLayout(top)
        top.addWidget(label("Missing field:"))
        self.missing_field_combo = QComboBox()
        self.missing_field_combo.addItems(["All", "vendor", "cost", "category"])
        self.missing_field_combo.setFixedWidth(140)
        self.missing_field_combo.currentTextChanged.connect(
            lambda _t: self._populate_missing())
        top.addWidget(self.missing_field_combo)
        self.missing_open_btn = button("Open product", self.open_selected_missing)
        top.addWidget(self.missing_open_btn)
        self.missing_enrich_selected_btn = button(
            "Bulk enrich selected…", self.enrich_selected_missing)
        top.addWidget(self.missing_enrich_selected_btn)
        self.missing_enrich_all_btn = button(
            "Bulk enrich all…", lambda: self.open_enrichment(target_rows=self._missing_rows))
        top.addWidget(self.missing_enrich_all_btn)
        self.missing_status = label("", "muted")
        top.addWidget(self.missing_status)
        top.addStretch(1)

        self.missing_columns = _missing_columns()
        self.missing_model = ListTableModel(self.missing_columns, [], row_key="iid")
        self.missing_table = QTableView()
        configure_table_view(self.missing_table, self.missing_model,
                             select_rows=True, single=False)
        autosize_columns(self.missing_table, self.missing_columns, stretch_key="title")
        self.missing_table.doubleClicked.connect(
            lambda _i: self.open_selected_missing())
        layout.addWidget(table_card(self.missing_table), 1)

    def set_missing_field(self, field: str) -> None:
        idx = self.missing_field_combo.findText(field)
        if idx >= 0:
            self.missing_field_combo.setCurrentIndex(idx)
        self._populate_missing()

    def _missing_source_rows(self) -> list[tuple[dict, list[str]]]:
        field = self.missing_field_combo.currentText()
        fields = list(dq.MISSING_FIELDS) if field == "All" else [field]
        by_key: dict[tuple[str, str], tuple[dict, set[str]]] = {}
        for f in fields:
            for row in self.analysis.get("missing", {}).get(f, []):
                key = (row["db_slug"], row["upc"])
                if key not in by_key:
                    by_key[key] = (row, set())
                by_key[key][1].add(f)
        return [(row, sorted(missing, key=lambda x: list(dq.MISSING_FIELDS).index(x)))
                for row, missing in by_key.values()]

    def _populate_missing(self):
        query = self.search_entry.text().strip().lower()
        entries: list[dict] = []
        display_rows: list[dict] = []
        source = self._missing_source_rows()
        for idx, (compact, missing_fields) in enumerate(source):
            rowvals = [compact.get(k) for k in
                       ("db_label", "upc", "title", "brand", "vendor", "category")]
            if query and not self._matches_query(rowvals):
                continue
            iid = f"miss:{idx}"
            missing_text = ", ".join(dq.FIELD_LABELS.get(f, f) for f in missing_fields)
            entries.append({"iid": iid, "row": compact, "missing": missing_fields})
            display_rows.append({
                **compact,
                "iid": iid,
                "missing_text": missing_text,
            })
        self._missing_rows = entries
        self.missing_model.set_rows(display_rows)
        self.missing_status.setText(f"{len(self._missing_rows)} product(s)")

    def _selected_missing_entries(self) -> list[dict]:
        sel = self.missing_table.selectionModel()
        if sel is None:
            return []
        out = []
        for index in sorted(sel.selectedRows(), key=lambda i: i.row()):
            row = index.row()
            if 0 <= row < len(self._missing_rows):
                out.append(self._missing_rows[row])
        return out

    def open_selected_missing(self):
        entries = self._selected_missing_entries()
        if not entries:
            return None
        first = entries[0]["row"]
        return self.app.open_data_quality_product(first["db_slug"], first["upc"])

    def _open_preview(self, proposals=None, *, source="cross-aisle", fields=None,
                      target_keys=None, source_slug=None,
                      title="Bulk enrichment preview"):
        if self._enrich_dialog is not None:
            try:
                self._enrich_dialog.close()
            except Exception:
                pass
            self._enrich_dialog = None
        dlg = EnrichPreviewDialog(
            self, self.app, self.rows, proposals=proposals, source=source,
            fields=fields or list(dq.ENRICH_FIELDS), target_keys=target_keys,
            source_slug=source_slug, title=title, parent=self,
            external_lookup=self.external_lookup)
        self._enrich_dialog = dlg
        dlg.show()
        return dlg

    def open_enrichment(self, target_rows=None):
        target_keys = None
        if target_rows:
            target_keys = set()
            for r in target_rows:
                if isinstance(r, dict) and "row" in r and isinstance(r["row"], dict):
                    target_keys.add((r["row"]["db_slug"], r["row"]["upc"]))
                elif isinstance(r, dict):
                    target_keys.add((r.get("db_slug") or r.get("_db_slug"),
                                     r.get("upc")))
        return self._open_preview(
            source="cross-aisle", fields=list(dq.MISSING_FIELDS),
            target_keys=target_keys, title="Bulk enrichment preview")

    def enrich_selected_missing(self):
        entries = self._selected_missing_entries()
        if not entries:
            self._notify("Data quality", "Select one or more rows to enrich first.",
                         status=self.missing_status)
            return None
        target_keys = {(e["row"]["db_slug"], e["row"]["upc"]) for e in entries}
        missing_fields: set[str] = set()
        for e in entries:
            missing_fields.update(e["missing"])
        fields = [f for f in dq.ENRICH_FIELDS if f in missing_fields] or list(dq.MISSING_FIELDS)
        return self._open_preview(
            source="cross-aisle", fields=fields, target_keys=target_keys,
            title=f"Bulk enrichment preview — {len(entries)} selected product(s)")

    # ------------------------------------------------------------- GS1 tab
    def _build_gs1_tab(self):
        layout = QVBoxLayout(self.gs1_tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        top = QHBoxLayout()
        layout.addLayout(top)
        top.addWidget(label(
            "GS1 check digit / length validation (reported only; scans/imports are not "
            "blocked). Jump to a product to correct its code manually.", "muted",
            wrap=True), 1)
        self.gs1_open_btn = button("Open product", self.open_selected_invalid)
        top.addWidget(self.gs1_open_btn)
        self.gs1_verified_btn = button("GS1 Verified ↗", lambda: self.open_gs1_verified(),
                                       tooltip="Manual browser lookup on gs1.org")
        top.addWidget(self.gs1_verified_btn)

        self.gs1_columns = _gs1_columns()
        self.gs1_model = ListTableModel(self.gs1_columns, [], row_key="iid")
        self.gs1_table = QTableView()
        configure_table_view(self.gs1_table, self.gs1_model, select_rows=True, single=True)
        autosize_columns(self.gs1_table, self.gs1_columns, stretch_key="title")
        self.gs1_table.doubleClicked.connect(lambda _i: self.open_selected_invalid())
        layout.addWidget(table_card(self.gs1_table), 1)
        self.gs1_status = label("", "muted")
        layout.addWidget(self.gs1_status)

    def _populate_gs1(self):
        query = self.search_entry.text().strip().lower()
        entries: list[dict] = []
        display_rows: list[dict] = []
        for idx, rec in enumerate(self.analysis.get("invalid_gtins") or []):
            vals = [rec.get(k) for k in ("db_label", "upc", "title", "brand")]
            if query and not self._matches_query(vals):
                continue
            iid = f"gs1:{idx}"
            gs = rec.get("gs1") or {}
            entries.append({"iid": iid, "row": rec})
            display_rows.append({
                **rec,
                "iid": iid,
                "issue_text": gs.get("reason", ""),
                "expected_text": "" if gs.get("expected") is None else str(gs.get("expected")),
            })
        self._invalid_rows = entries
        self.gs1_model.set_rows(display_rows)
        self.gs1_status.setText(f"{len(self._invalid_rows)} invalid GS1 code(s)")

    def _selected_invalid_entry(self):
        sel = self.gs1_table.selectionModel()
        if sel is None:
            return None
        rows = sel.selectedRows()
        if not rows:
            return None
        idx = rows[0].row()
        if 0 <= idx < len(self._invalid_rows):
            return self._invalid_rows[idx]
        return None

    def open_selected_invalid(self):
        entry = self._selected_invalid_entry()
        if not entry:
            return None
        return self.app.open_data_quality_product(
            entry["row"]["db_slug"], entry["row"]["upc"])

    def open_gs1_verified(self, entry: dict | None = None):
        """Open the GS1 Verified URL for the selected invalid code (injectable)."""
        entry = entry or self._selected_invalid_entry()
        if not entry:
            return None
        upc = entry["row"]["upc"]
        url = gs1_verified_url(upc)
        opener = None
        for name in ("url_opener", "open_url_callback"):
            candidate = getattr(self, name, None)
            if callable(candidate):
                opener = candidate
                break
        if opener is None:
            app = getattr(self, "app", None)
            app_cb = getattr(app, "open_url_callback", None) if app else None
            if callable(app_cb):
                opener = app_cb
        if opener is not None:
            opener(url)
        else:
            QDesktopServices.openUrl(QUrl(url))
        return url


# ---------------------------------------------------------------------------
# Enrichment preview dialog
# ---------------------------------------------------------------------------
class EnrichPreviewDialog(QDialog):
    """Choose source/fields/scope, preview, then apply only empty fields."""

    def __init__(self, owner, app, rows, proposals=None, target_keys=None,
                 source_slug=None, title="Bulk enrichment preview", fields=None,
                 parent=None, *, source="cross-aisle", external_lookup=None,
                 background: bool = True):
        super().__init__(parent)
        self.owner = owner
        self.app = app
        self.rows = list(rows or [])
        self.target_keys = set(target_keys) if target_keys else None
        self.source_slug = source_slug
        self.external_lookup = external_lookup
        self.background = bool(background)
        self.proposals: list[dict] = []
        self._pending_external = None
        self._worker = None
        self.setWindowTitle(title)
        self.setModal(False)
        self.resize(1040, 620)
        self.setMinimumSize(820, 480)
        self.allowed_categories = _allowed_categories_for(owner, app)
        labels = _labels_for(app)
        self.db_labels = labels

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 10)
        outer.setSpacing(6)

        controls = QVBoxLayout()
        outer.addLayout(controls)
        src_row = QHBoxLayout()
        controls.addLayout(src_row)
        src_row.addWidget(label("Source:"))
        self.source_combo = QComboBox()
        self.source_combo.addItems(["cross-aisle", "external"])
        idx = self.source_combo.findText(source)
        if idx >= 0:
            self.source_combo.setCurrentIndex(idx)
        self.source_combo.setFixedWidth(140)
        src_row.addWidget(self.source_combo)
        src_row.addWidget(label(
            "(cross-aisle = same UPC in another aisle DB; external = online lookup chain)",
            "muted"))
        src_row.addStretch(1)

        controls.addWidget(label("Fields (only empty target fields are filled):"))
        fields_grid = QGridLayout()
        controls.addLayout(fields_grid)
        chosen = set(fields or dq.MISSING_FIELDS)
        self.field_checks: dict[str, QCheckBox] = {}
        for i, field in enumerate(dq.ENRICH_FIELDS):
            cb = QCheckBox(dq.FIELD_LABELS.get(field, field))
            cb.setChecked(field in chosen)
            fields_grid.addWidget(cb, i // 4, i % 4, Qt.AlignmentFlag.AlignLeft)
            self.field_checks[field] = cb
        self.field_vars = self.field_checks

        controls.addWidget(label("Database scope:"))
        scope_grid = QGridLayout()
        controls.addLayout(scope_grid)
        self.scope_checks: dict[str, QCheckBox] = {}
        scope_labels = sorted(labels.values(), key=lambda s: s.lower())
        for i, lbl in enumerate(scope_labels):
            slug = app_db_slug(lbl)
            cb = QCheckBox(lbl)
            cb.setChecked(True)
            scope_grid.addWidget(cb, i // 5, i % 5, Qt.AlignmentFlag.AlignLeft)
            self.scope_checks[slug] = cb
        self.scope_vars = self.scope_checks

        self.notice_label = label(
            "Preview only fills empty fields; existing values are never overwritten.",
            "muted", wrap=True)
        outer.addWidget(self.notice_label)

        self.preview_columns = _preview_columns()
        self.preview_model = ListTableModel(self.preview_columns, [], row_key="iid")
        self.preview_table = QTableView()
        configure_table_view(self.preview_table, self.preview_model,
                             select_rows=True, single=False)
        autosize_columns(self.preview_table, self.preview_columns, stretch_key="fills")
        self.preview_table.selectionModel().selectionChanged.connect(
            lambda *_a: self._update_apply_label())
        outer.addWidget(table_card(self.preview_table), 1)

        actions = QHBoxLayout()
        outer.addLayout(actions)
        self.preview_btn = button("Preview", lambda: self.run_preview())
        actions.addWidget(self.preview_btn)
        self.select_all_btn = button("Select all", self.select_all)
        actions.addWidget(self.select_all_btn)
        self.clear_selection_btn = button("Clear selection", self.clear_selection)
        actions.addWidget(self.clear_selection_btn)
        self.apply_btn = button("Apply selected (0)", self.apply_selected, "primary")
        self.apply_btn.setEnabled(False)
        actions.addWidget(self.apply_btn)
        self.status_label = label("", "muted")
        actions.addWidget(self.status_label)
        actions.addStretch(1)
        self.close_btn = button("Close", self.close)
        actions.addWidget(self.close_btn)

        if proposals is not None:
            self._populate_preview(
                proposals, notice=f"{len(proposals or [])} proposal(s) ready (previewed).")
            self.status_label.setText("")
        else:
            self.status_label.setText("Choose source/fields/scope, then Preview.")

    # ------------------------------------------------------------- controls
    def set_source(self, source: str) -> None:
        idx = self.source_combo.findText(source)
        if idx >= 0:
            self.source_combo.setCurrentIndex(idx)

    def set_fields(self, fields: Iterable[str]) -> None:
        chosen = set(fields or [])
        for field, cb in self.field_checks.items():
            cb.setChecked(field in chosen)

    def set_scope(self, slugs: Iterable[str] | None) -> None:
        if slugs is None:
            for cb in self.scope_checks.values():
                cb.setChecked(True)
            return
        chosen = set(slugs)
        for slug, cb in self.scope_checks.items():
            cb.setChecked(slug in chosen)

    def _selected_fields(self) -> list[str]:
        return [f for f in dq.ENRICH_FIELDS if self.field_checks[f].isChecked()]

    def _selected_scope_slugs(self) -> set[str] | None:
        chosen = {slug for slug, cb in self.scope_checks.items() if cb.isChecked()}
        if not chosen:
            return set()
        if len(chosen) >= len(self.scope_checks):
            return None
        return chosen

    def _target_keys_for_run(self) -> set[tuple[str, str]] | None:
        keys = set(self.target_keys) if self.target_keys is not None else None
        scope = self._selected_scope_slugs()
        if scope is not None:
            if keys is not None:
                keys = {(s, u) for (s, u) in keys if s in scope}
            else:
                keys = {(_row_slug(r), str(r.get("upc") or "").strip())
                        for r in self.rows if _row_slug(r) in scope}
        return keys

    # -------------------------------------------------------- lookup hooks
    def _resolve_external_lookup(self) -> tuple[Callable, bool]:
        sources = (
            self,
            self.owner if self.owner is not None else None,
            self.app,
        )
        for src in sources:
            if src is None:
                continue
            for name in ("external_lookup", "_external_lookup", "lookup_fn",
                         "external_lookup_fn"):
                candidate = getattr(src, name, None)
                if callable(candidate):
                    return candidate, True
        run_chain = getattr(self.app, "_run_lookup_chain", None)
        if callable(run_chain):
            return run_chain, False
        return default_external_lookup, False

    @staticmethod
    def _run_lookups(upcs: list[str], lookup_fn: Callable) -> tuple[dict, list[dict]]:
        lookups: dict[str, dict] = {}
        errors: list[dict] = []
        for upc in upcs:
            try:
                info, hits, had_error, err = normalize_lookup_result(lookup_fn(upc))
                found = bool(info.get("lookup_status") == "found")
                lookups[upc] = {
                    "found": found,
                    "source": (hits[0] if hits else ""),
                    "info": info if found else {},
                    "had_error": bool(had_error),
                }
                if had_error and not found:
                    errors.append({"upc": upc, "error": err or "lookup request failed"})
            except Exception as exc:
                errors.append({"upc": upc, "error": str(exc)})
        return lookups, errors

    # ------------------------------------------------------------- preview
    def run_preview(self, background: bool | None = None):
        source = self.source_combo.currentText().strip()
        fields = self._selected_fields()
        if not fields:
            self.notice_label.setText("Choose at least one field before previewing.")
            return None
        target_keys = self._target_keys_for_run()
        if target_keys is not None and not target_keys:
            self._populate_preview(
                [], notice="No target rows match the selected database scope.")
            return []
        if source == "cross-aisle":
            proposals = dq.build_cross_aisle_preview(
                self.rows, target_keys=target_keys, fields=fields,
                source_slug=self.source_slug,
                allowed_categories=self.allowed_categories)
            self._populate_preview(
                proposals, notice=f"{len(proposals)} cross-aisle proposal(s) ready.")
            return proposals
        # External lookup chain.  Injected callables default to synchronous (no
        # network); the real lookup chain runs on a worker thread by default so
        # the UI stays responsive.
        candidates = dq.enrich_targets(self.rows, target_keys=target_keys, fields=fields)
        upcs = list(dict.fromkeys([
            str(r.get("upc") or "").strip() for r in candidates
            if str(r.get("upc") or "").strip()]))
        truncated = len(upcs) > 50
        upcs = upcs[:50]
        if not upcs:
            self._populate_preview([], notice="No target rows have empty selected fields.")
            return []
        lookup_fn, injected = self._resolve_external_lookup()
        use_thread = background if background is not None else (self.background and not injected)
        self.preview_btn.setEnabled(False)
        self.apply_btn.setEnabled(False)
        self.notice_label.setText(
            f"Looking up {len(upcs)} UPC(s)…"
            + (" (first 50 only; refine scope/targets for more)" if truncated else ""))
        if use_thread:
            def on_done(result):
                if isinstance(result, tuple) and len(result) == 2:
                    lookups, errors = result
                else:
                    lookups, errors = {}, [{"upc": "", "error": "bad worker result"}]
                self._finish_external(lookups, target_keys, fields, upcs,
                                      truncated, errors)

            def on_error(msg):
                self.preview_btn.setEnabled(True)
                self.notice_label.setText(f"Lookup failed: {msg}")

            self._worker = start_worker(
                self, self._run_lookups, on_done, on_error, upcs, lookup_fn)
            return None
        lookups, errors = self._run_lookups(upcs, lookup_fn)
        return self._finish_external(lookups, target_keys, fields, upcs,
                                     truncated, errors)

    def _finish_external(self, lookups, target_keys, fields, upcs, truncated, errors):
        proposals = dq.build_external_preview(
            self.rows, lookups, target_keys=target_keys, fields=fields,
            allowed_categories=self.allowed_categories)
        self.preview_btn.setEnabled(True)
        note = f"{len(proposals)} external proposal(s) from {len(upcs)} UPC lookup(s)."
        if truncated:
            note += " Limited to first 50 UPCs — refine scope/targets for more."
        if errors:
            note += f" {len(errors)} lookup error(s)."
        self._populate_preview(proposals, notice=note)
        return proposals

    def _populate_preview(self, proposals: list[dict], notice: str = "") -> None:
        self.proposals = list(proposals or [])
        display_rows = []
        for idx, prop in enumerate(self.proposals):
            display_rows.append({
                "iid": f"p{idx}",
                "_idx": idx,
                "db_label": prop.get("db_label") or "",
                "upc": prop.get("upc") or "",
                "title": prop.get("title") or "",
                "fills": dq.describe_proposal(prop),
                "source": prop.get("source") or "",
            })
        self.preview_model.set_rows(display_rows)
        self.preview_table.clearSelection()
        if display_rows:
            self.preview_table.selectAll()
        self.notice_label.setText(notice or f"{len(self.proposals)} proposal(s).")
        self._update_apply_label()

    # ----------------------------------------------------------- selection
    def _selected_preview_proposals(self) -> list[dict]:
        sel = self.preview_table.selectionModel()
        if sel is None:
            return []
        rows_idx = sorted({i.row() for i in sel.selectedRows()})
        if not rows_idx:
            rows_idx = sorted({i.row() for i in sel.selectedIndexes()})
        chosen = []
        for r in rows_idx:
            row = self.preview_model.row_at(r)
            if not row:
                continue
            idx = row.get("_idx")
            if isinstance(idx, int) and 0 <= idx < len(self.proposals):
                chosen.append(self.proposals[idx])
        return chosen

    def _update_apply_label(self):
        count = 0
        sel = self.preview_table.selectionModel()
        if sel is not None:
            count = len({i.row() for i in sel.selectedRows()})
        self.apply_btn.setText(f"Apply selected ({count})")
        self.apply_btn.setEnabled(bool(count and self.proposals))

    def select_all(self):
        if self.preview_model.rowCount() > 0:
            self.preview_table.selectAll()
        self._update_apply_label()

    def clear_selection(self):
        self.preview_table.clearSelection()
        self._update_apply_label()

    def apply_selected(self):
        chosen = self._selected_preview_proposals()
        if not chosen:
            return None
        apply_fn = getattr(self.app, "apply_data_quality_proposals", None)
        if callable(apply_fn):
            res = apply_fn(chosen, allowed_categories=self.allowed_categories)
        else:
            res = apply_proposals_fallback(
                self.app, chosen, allowed_categories=self.allowed_categories)
        res = res or {}
        msg = (f"Applied {res.get('applied_rows', 0)} row(s), "
               f"{res.get('applied_fields', 0)} empty field(s) filled; "
               f"skipped {res.get('skipped', 0)} (existing or stale); "
               f"errors {len(res.get('errors', []))}")
        self.status_label.setText(msg)
        self.notice_label.setText(msg)
        if self.owner is not None and hasattr(self.owner, "reload_report"):
            try:
                self.owner.reload_report()
            except RuntimeError:
                pass
        return res


# ---------------------------------------------------------------------------
# Window helpers
# ---------------------------------------------------------------------------
def open_data_quality_dialog(app, parent=None, *, confirm=None, choose=None,
                             notify=None, external_lookup=None,
                             url_opener=None) -> DataQualityDialog:
    """Show (or reuse/raise) the non-modal data-quality report dialog."""
    existing = getattr(app, "_data_quality_dialog", None)
    if existing is not None:
        try:
            if url_opener is not None:
                try:
                    existing.url_opener = url_opener
                except Exception:
                    pass
            existing.reload_report()
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return existing
        except RuntimeError:
            pass
        except Exception:
            pass
    p = parent
    if p is None and isinstance(app, QWidget):
        p = app
    dlg = DataQualityDialog(app, p, confirm=confirm, choose=choose,
                            notify=notify, external_lookup=external_lookup,
                            url_opener=url_opener)
    try:
        setattr(app, "_data_quality_dialog", dlg)
    except Exception:
        pass
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    return dlg


__all__ = [
    "DataQualityDialog", "EnrichPreviewDialog", "open_data_quality_dialog",
    "app_db_slug", "gs1_verified_url", "default_external_lookup",
    "normalize_lookup_result", "apply_proposals_fallback", "_ChoiceDialog",
]
