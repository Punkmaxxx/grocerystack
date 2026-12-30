"""PySide6 Sync Data dialog, Live Mode conflict dialog and live mirror DB.

Ported from the upstream Tk ``scanner_app.py`` ``SyncDataDialog``,
``LiveConflictDialog`` and ``LiveInventoryDB`` classes.  All cloud operations
go through ``app.cloud_api`` (default: upstream ``cloud_sync`` module) so tests
can inject fakes and never touch the network.
"""
from __future__ import annotations

import inspect
import queue

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from suiteqt.dialogs import BaseDialog, button_row, form_grid, add_form_row
from suiteqt.theme import PAL, font_css
from suiteqt.widgets import button, hline, label
from suiteqt.workers import start_worker

from bridge import idb


def _confirm_default(parent, title: str, text: str) -> bool:
    res = QMessageBox.question(
        parent, title, text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No)
    return res == QMessageBox.StandardButton.Yes


class SyncDataDialog(BaseDialog):
    """Ask how the local catalog copy should sync with the cloud catalog."""

    MODES = (
        ("merge", "Merge both ways (recommended)",
         "Add local new items to the cloud AND bring cloud new items into local. "
         "Existing items are never overwritten and cloud quantities are untouched."),
        ("override", "Override cloud with local (push deletes & moves)",
         "Make the cloud catalog match this computer: local products overwrite/add to "
         "cloud, cloud-only products and extra cloud databases are removed, and moved "
         "items leave their old database. Cloud backup is saved locally first."),
        ("push", "Add local new items to cloud only",
         "Upload items/databases present in your local copy but missing from the cloud. "
         "Existing cloud items and quantities are not changed."),
        ("pull", "Bring cloud new items into local only",
         "Download items/databases scanned on another device that are missing locally. "
         "Existing local items and quantities are not changed."),
        ("wipe", "Wipe local & refresh from cloud",
         "Back up local database files, then completely replace the local catalog with "
         "the cloud copy (recovery/corruption or fresh device setup). Cloud is untouched."),
    )

    def __init__(self, app):
        super().__init__(app, "Sync Data")
        self.app = app
        self._running = False
        self._closed = False
        self._events: queue.Queue = queue.Queue()
        self._run_mode: str | None = None
        self.completed = False
        self.finished_ok: bool | None = None
        self.last_summary = ""
        self.failed_error = ""
        self.confirm = lambda title, text: _confirm_default(self, title, text)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(40)
        self._poll_timer.timeout.connect(self._poll_events)
        self.setModal(True)
        self.setMinimumWidth(660)

        api = app.cloud_api
        path = getattr(app, "cloud_config_path", None)
        cfg = api.load_cloud_config(path)
        self.loaded_config = cfg

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 16, 22, 16)
        outer.setSpacing(8)
        outer.addWidget(label("Sync Data", "dialogTitle"))
        outer.addWidget(label(
            "How do you want to sync this computer's catalog copy with the cloud catalog?",
            "muted", wrap=True))

        modes_widget = QWidget()
        modes_layout = QVBoxLayout(modes_widget)
        modes_layout.setContentsMargins(0, 6, 0, 6)
        modes_layout.setSpacing(6)
        self.mode_buttons: dict[str, QRadioButton] = {}
        self.mode_descriptions: dict[str, QLabel] = {}
        for value, title, desc in self.MODES:
            rb = QRadioButton(title)
            rb.setStyleSheet(f"font-weight: 500; {font_css(1.0)}")
            rb.setChecked(value == "merge")
            modes_layout.addWidget(rb)
            desc_label = QLabel(desc)
            desc_label.setWordWrap(True)
            desc_label.setStyleSheet(f"color: {PAL['secondary']}; {font_css(0.85)}")
            desc_label.setContentsMargins(24, 0, 0, 0)
            modes_layout.addWidget(desc_label)
            self.mode_buttons[value] = rb
            self.mode_descriptions[value] = desc_label
        outer.addWidget(modes_widget)

        conn = form_grid()
        self.url_edit = QLineEdit(cfg.url or api.DEFAULT_CLOUD_URL)
        add_form_row(conn, 0, "Cloud URL:", self.url_edit)
        self.token_edit = QLineEdit(cfg.token)
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        add_form_row(conn, 1, "Sync token:", self.token_edit)
        outer.addLayout(conn)
        outer.addWidget(label(
            "Stored only in the git-ignored cloud-sync.json (mode 0600) for this computer.",
            "muted", wrap=True))

        outer.addWidget(hline())
        self.status_label = label("Ready.", wrap=True)
        outer.addWidget(self.status_label)
        self.error_label = label("", "error", wrap=True)
        self.error_label.setStyleSheet(f"color: {PAL['orange']};")
        outer.addWidget(self.error_label)

        self.close_btn = button("Close", self.close)
        self.run_btn = button("Run Sync", self._run, "primary")
        outer.addLayout(button_row(self.close_btn, self.run_btn, stretch=True))

    # -- helpers -----------------------------------------------------------
    def current_mode(self) -> str:
        for value, rb in self.mode_buttons.items():
            if rb.isChecked():
                return value
        return "merge"

    def set_mode(self, mode: str) -> bool:
        rb = self.mode_buttons.get(mode)
        if rb is None:
            return False
        rb.setChecked(True)
        return True

    def _set_status(self, text: str) -> None:
        self.status_label.setText(str(text))

    def _mark_closed(self) -> None:
        self._closed = True
        self._poll_timer.stop()
        if getattr(self.app, "_sync_data_dialog", None) is self:
            self.app._sync_data_dialog = None

    def closeEvent(self, event) -> None:  # noqa: N802
        self._mark_closed()
        super().closeEvent(event)

    def reject(self) -> None:  # noqa: D401 - Qt override
        self._mark_closed()
        super().reject()

    def _poll_events(self) -> None:
        if self._closed:
            self._poll_timer.stop()
            return
        try:
            while True:
                ev = self._events.get_nowait()
                if not ev:
                    continue
                if ev[0] == "status":
                    self._set_status(str(ev[1]))
        except queue.Empty:
            pass

    # -- run ---------------------------------------------------------------
    def _run(self) -> bool:
        if self._running:
            return False
        url = self.url_edit.text().strip().rstrip("/")
        token = self.token_edit.text().strip()
        if not url or not token:
            self.error_label.setText("Enter the cloud URL and sync token first.")
            return False
        mode = self.current_mode()
        if mode == "wipe":
            if not self.confirm(
                    "Wipe local & refresh",
                    "Back up all local databases, then completely replace the local "
                    "catalog with the cloud copy?\n\nCloud data is not affected."):
                return False
        if mode == "override":
            if not self.confirm(
                    "Override cloud with local",
                    "Make the cloud catalog match this computer?\n\n"
                    "• Local products overwrite/add to the cloud (including edits and quantities)\n"
                    "• Cloud products missing locally are deleted (moved sources, pruned items)\n"
                    "• Cloud databases missing locally are removed\n"
                    "• A backup of the current cloud catalog is saved locally first\n\n"
                    "Use this after reorganizing/moving items or pruning locally."):
                return False
        api = self.app.cloud_api
        path = getattr(self.app, "cloud_config_path", None)
        try:
            api.save_cloud_config(url, token, path)
        except OSError as exc:
            self.error_label.setText(f"Could not save cloud sync settings: {exc}")
            return False
        cfg = api.CloudConfig(url=url, token=token)
        self.error_label.setText("")
        self._running = True
        self.completed = False
        self.finished_ok = None
        self.last_summary = ""
        self.failed_error = ""
        self._run_mode = mode
        self.run_btn.setEnabled(False)
        self.close_btn.setEnabled(False)
        self._set_status("Starting sync…")
        if mode == "wipe":
            self.app._cloud_sync_before_wipe()
        self._poll_timer.start()
        try:
            start_worker(self, lambda: self._worker(mode, cfg),
                         on_done=self._on_worker_done,
                         on_error=self._on_worker_error)
        except Exception as exc:
            self._finish(mode, None, exc)
        return True

    def _worker(self, mode: str, cfg):
        progress = lambda msg: self._events.put(("status", msg))
        api = self.app.cloud_api
        try:
            try:
                self.app._cloud_pause_for_manual()
            except Exception:
                pass
            if mode == "push":
                result = api.push_local_additions(
                    self.app.registry, cfg, progress=progress)
            elif mode == "pull":
                result = api.pull_cloud_additions(
                    self.app.registry, cfg, progress=progress)
            elif mode == "merge":
                result = api.merge_catalogs(
                    self.app.registry, cfg, progress=progress)
            elif mode == "override":
                result = api.override_cloud_catalog(
                    self.app.registry, cfg, progress=progress)
            else:
                result = api.wipe_local_refresh(
                    self.app.registry, cfg, progress=progress)
            return result
        finally:
            if self._closed:
                try:
                    self.app._cloud_resume_after_manual()
                except Exception:
                    pass

    def _on_worker_done(self, result) -> None:
        if self._closed:
            return
        self._finish(self._run_mode, result, None)

    def _on_worker_error(self, message) -> None:
        if self._closed:
            return
        self._finish(self._run_mode, None, str(message))

    def _finish(self, mode: str, result, error) -> None:
        self._running = False
        self._poll_timer.stop()
        if self._closed:
            return
        self.run_btn.setEnabled(True)
        self.close_btn.setEnabled(True)
        api = self.app.cloud_api
        try:
            if error is not None:
                err = str(error)
                self.failed_error = err
                self.error_label.setText(f"Sync failed: {err}")
                self._set_status("Sync did not complete.")
                self.app._log(f"Sync Data ({mode}) failed: {err}")
                if mode == "wipe":
                    self.app._reopen_db_after_sync()
                self.finished_ok = False
            else:
                summary = api.summarize_result(mode, result)
                self.last_summary = summary
                self._set_status(summary)
                self.app._log("Sync Data — " + summary)
                self.app._reopen_db_after_sync()
                self.finished_ok = True
        finally:
            self.completed = True
            try:
                self.app._cloud_resume_after_manual()
            except Exception:
                pass


class LiveConflictDialog(BaseDialog):
    """Alert + two choices when a cloud item changed on another device."""

    def __init__(self, app, data: dict):
        super().__init__(app, "Item changed elsewhere")
        self.app = app
        self.choice = "keep"
        self.data = data or {}
        self._closed = False
        self.setModal(True)
        self.setMinimumWidth(560)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 16, 22, 16)
        outer.setSpacing(6)
        title = label("⚠ This item is being edited/added elsewhere", "dialogTitle")
        title.setStyleSheet(f"color: {PAL['orange']};")
        outer.addWidget(title)
        msg = self.data.get("message") or "This item was changed on another device."
        self.message_label = label(msg, wrap=True)
        outer.addWidget(self.message_label)
        c = self.data.get("conflict") or {}
        prod = self.data.get("product") or self.data.get("entry") or {}
        bits = []
        if prod.get("title"):
            bits.append(str(prod.get("title")))
        if prod.get("upc") or c.get("upc"):
            bits.append(f"UPC {prod.get('upc') or c.get('upc')}")
        if prod.get("id"):
            bits.append(f"entry #{prod.get('id')}")
        if prod.get("expiration_date"):
            bits.append(
                f"expires {prod.get('expiration_date')} · qty {prod.get('quantity')}")
        if prod.get("quantity_on_hand") is not None:
            bits.append(f"current qty {prod.get('quantity_on_hand')}")
        if c.get("updated_by"):
            bits.append(f"last changed by {c.get('updated_by')}")
        if c.get("expected_rev") is not None and c.get("current_rev") is not None:
            bits.append(f"rev {c.get('expected_rev')} → {c.get('current_rev')}")
        self.bits_label = label(" · ".join(bits), "muted", wrap=True)
        outer.addWidget(self.bits_label)

        conflicts = self.data.get("conflicts")
        self.conflicts_label = None
        if isinstance(conflicts, list) and conflicts:
            lines = []
            for item in conflicts:
                if not isinstance(item, dict):
                    continue
                label_txt = item.get("label") or str(item.get("field") or "").replace("_", " ")
                yours = item.get("base_value")
                theirs = item.get("current_value")
                who = item.get("updated_by") or ""
                lines.append(
                    f"• {label_txt}: yours “{yours if yours is not None else '—'}” · "
                    f"theirs “{theirs if theirs is not None else '—'}”"
                    + (f" · {who}" if who else ""))
            if lines:
                self.conflicts_label = label("\n".join(lines), wrap=True)
                outer.addWidget(self.conflicts_label)

        outer.addWidget(label(
            "Keep existing data keeps the other device's values for the conflicting "
            "field(s) and saves your other changes. Force this add/edit overwrites "
            "the conflicting field(s) with your change.", "muted", wrap=True))
        outer.addWidget(hline())
        self.keep_btn = button("Keep existing data", lambda: self._pick("keep"))
        self.force_btn = button("Force this add/edit", lambda: self._pick("force"))
        self.force_btn.setStyleSheet(
            f"background: {PAL['orange']}; color: white; font-weight: 500;")
        outer.addLayout(button_row(self.keep_btn, self.force_btn, stretch=True))

    def _pick(self, choice: str) -> None:
        if self._closed:
            return
        self._closed = True
        self.choice = choice
        self.accept()

    def reject(self) -> None:  # noqa: D401 - Escape / close keeps existing data
        if not self._closed:
            self._closed = True
            self.choice = "keep"
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._closed:
            self._closed = True
            self.choice = "keep"
        super().closeEvent(event)


class LiveInventoryDB(idb.InventoryDB):
    """SQLite mirror database whose mutations go through the cloud API."""

    def __init__(self, path: str, app):
        super().__init__(path)
        self.app = app

    def update_fields(self, code, fields, base_fields=None, history=True):
        return self.app._live_update_fields(code, fields, base_fields=base_fields)

    def set_quantity(self, code, quantity, history=True):
        return self.app._live_set_quantity(code, quantity)

    def delete(self, code, history=True):
        return self.app._live_delete_product(code)


__all__ = ["SyncDataDialog", "LiveConflictDialog", "LiveInventoryDB"]
