"""Dialogs for the PySide6 CoPOS Bridge: category mapping editor + backups."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QTableView,
    QVBoxLayout,
)

from suiteqt.dialogs import BaseDialog, add_form_row, button_row, form_grid
from suiteqt.models import ListTableModel
from suiteqt.widgets import button, hline, label, table_card
from suiteqt.tableview import notify

import qt_logic as ql
from qt_models import BACKUP_COLUMNS, backup_rows, configure_app_table


class MappingDialog(BaseDialog):
    """Edit one local-category -> CoPOS mapping entry (incl. optional overrides)."""

    def __init__(self, parent, category: str, entry: dict):
        super().__init__(parent, f"Map category — {category}")
        self.category = category
        self.setMinimumWidth(460)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(label(category, "dialogTitle"))
        grid = form_grid()
        self.code_edit = QLineEdit(str(entry.get("code", "") or ""))
        self.description_edit = QLineEdit(str(entry.get("description", "") or ""))
        self.department_edit = QLineEdit(str(entry.get("department", "") or ""))
        self.random_weight_edit = QLineEdit(str(entry.get("random_weight", "N") or "N"))
        self.margin_edit = QLineEdit(
            "" if entry.get("margin") in (None, "") else str(entry.get("margin")))
        self.vendor_edit = QLineEdit(str(entry.get("vendor", "") or ""))
        self.cost_edit = QLineEdit(
            "" if entry.get("cost") in (None, "") else str(entry.get("cost")))
        self.price_edit = QLineEdit(
            "" if entry.get("price") in (None, "") else str(entry.get("price")))
        fields = [
            ("CoPOS category code (max 8)", self.code_edit, "max 8 chars, upper-cased"),
            ("CoPOS description (max 30)", self.description_edit, "max 30 chars"),
            ("Department #", self.department_edit, None),
            ("Random weight (Y/N)", self.random_weight_edit, None),
            ("Default margin %", self.margin_edit, None),
            ("Vendor override (optional)", self.vendor_edit, "blank = default vendor"),
            ("Cost override (optional)", self.cost_edit, "blank = computed cost"),
            ("Price override (optional)", self.price_edit, "blank = local SRP"),
        ]
        for row, (text, widget, hint) in enumerate(fields):
            add_form_row(grid, row, text, widget, hint)
        outer.addLayout(grid)
        outer.addWidget(label(
            "Vendor / cost / price overrides apply to items in this category when set; "
            "leave them blank to use the normal conversion.", "muted", wrap=True))
        outer.addWidget(hline())
        cancel_btn = button("Cancel", self.reject)
        save_btn = button("Save mapping", self.accept, "primary")
        save_btn.setDefault(True)
        outer.addLayout(button_row(cancel_btn, save_btn))
        self.code_edit.setMaxLength(8)
        self.description_edit.setMaxLength(30)
        self._initial_values = self.values()

    def is_dirty(self) -> bool:
        return self.values() != self._initial_values

    def values(self) -> dict:
        return {
            "code": self.code_edit.text(),
            "description": self.description_edit.text(),
            "department": self.department_edit.text(),
            "random_weight": self.random_weight_edit.text(),
            "margin": self.margin_edit.text(),
            "vendor": self.vendor_edit.text(),
            "cost": self.cost_edit.text(),
            "price": self.price_edit.text(),
        }


class BackupsDialog(BaseDialog):
    """List recorded CoPOS import/amend snapshots with Restore / Delete / Prune."""

    def __init__(self, app, base_dir: str | None = None, parent=None):
        super().__init__(parent or app, "CoPOS Import Backups")
        self.app = app
        self.base_dir = base_dir or getattr(app, "barcode_dir", "")
        self.ledger = ql.bk.BackupLedger(self.base_dir)
        self.on_restored = None
        self.resize(1040, 500)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(8)

        header = QHBoxLayout()
        header.addWidget(label("Import backups & restore", "dialogTitle"))
        header.addStretch(1)
        self.status_label = label("", "muted")
        header.addWidget(self.status_label)
        outer.addLayout(header)
        outer.addWidget(label(f"Ledger: {self.ledger.ledger_path}", "muted", wrap=True))

        self.model = ListTableModel(BACKUP_COLUMNS, [])
        self.view = QTableView()
        configure_app_table(self.view, self.model, BACKUP_COLUMNS)
        outer.addWidget(table_card(self.view), 1)

        self.restore_btn = button("Restore selected…", lambda: self.restore_selected(), "primary")
        self.delete_btn = button("Delete selected…", lambda: self.delete_selected())
        self.prune_btn = button("Prune old (keep 20)", lambda: self.prune_old())
        self.refresh_btn = button("Refresh", self.refresh)
        self.close_btn = button("Close", self.reject)
        outer.addLayout(button_row(
            self.restore_btn, self.delete_btn, self.prune_btn, self.refresh_btn,
            self.close_btn))
        self._by_id: dict[str, dict] = {}
        self.refresh()

    # -- listing ---------------------------------------------------------
    def refresh(self) -> list[dict]:
        records = [r for r in self.ledger.records(include_pruned=False)
                   if r.get("event") in ("import", "pre-restore")]
        rows = backup_rows(records)
        self._by_id = {r["id"]: r.get("_record") for r in rows}
        self.model.set_rows(rows)
        self.status_label.setText(f"{len(records)} backup(s) · keep 20 per target")
        return records

    def select_backup(self, backup_id: str) -> bool:
        index = self.model.index_of_key(backup_id)
        if index < 0:
            return False
        self.view.selectRow(index)
        return True

    def selected_record(self) -> dict | None:
        selection = self.view.selectionModel()
        if selection is None:
            return None
        rows = selection.selectedRows()
        if not rows:
            return None
        row = self.model.row_at(rows[0].row())
        return (row or {}).get("_record")

    # -- actions ---------------------------------------------------------
    def restore_selected(self, confirm: bool = True):
        record = self.selected_record()
        if not record:
            self.app.show_info("CoPOS Import Backups", "Select a backup to restore first.")
            return None
        return self.restore_id(record["id"], confirm=confirm)

    def restore_id(self, backup_id: str, confirm: bool = True):
        record = self.ledger.get(backup_id)
        if not record:
            self.app.show_error("CoPOS Import Backups",
                                f"Backup {backup_id} was not found.")
            return None
        if confirm and not self.app.ask_yes_no(
            "Restore CoPOS import backup",
            f"Restore {record.get('kind')} backup {backup_id}?\n\n"
            "The current state is snapshotted first, so this restore is itself reversible.\n"
            "It is best to close barcode-inventory before restoring local SQLite files.",
        ):
            return None
        try:
            result = self.ledger.restore(backup_id)
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.app.log(f"ERROR restoring backup {backup_id}: {exc}")
            self.app.show_error("Restore failed", str(exc))
            return None
        message = (f"Restored {len(result.get('restored', []))} file(s); removed "
                   f"{len(result.get('removed', []))} import-created file(s). Safety backup: "
                   f"{result.get('safety_backup_id')}")
        self.app.log(f"Restored backup {backup_id}: {message}")
        self.status_label.setText(message)
        notify(self, f"Restored backup {backup_id}", "success")
        self.refresh()
        if self.on_restored is not None:
            try:
                self.on_restored(result)
            except Exception:
                pass
        else:
            try:
                self.app.reload_export_preview()
            except Exception:
                pass
        return result

    def delete_selected(self, confirm: bool = True):
        record = self.selected_record()
        if not record:
            self.app.show_info("CoPOS Import Backups", "Select a backup to delete first.")
            return None
        if record.get("event") == "restore":
            self.app.show_info("CoPOS Import Backups",
                               "Restore history rows cannot be deleted.")
            return None
        if confirm and not self.app.ask_yes_no(
            "Delete CoPOS import backup",
            f"Delete backup {record['id']}?\n{record.get('backup_dir', '')}\n\n"
            "This removes the snapshot directory; the ledger row stays as history.",
        ):
            return None
        try:
            result = self.ledger.delete(record["id"])
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.app.show_error("Delete failed", str(exc))
            return None
        self.app.log(f"Deleted CoPOS import backup {record['id']}")
        notify(self, f"Deleted backup {record['id']}", "success")
        self.refresh()
        return result

    def prune_old(self, confirm: bool = True):
        if confirm and not self.app.ask_yes_no(
            "Prune old backups",
            "Keep only the 20 newest backup snapshots per target and remove older ones?",
        ):
            return None
        pruned = self.ledger.prune(keep=ql.bk.KEEP_DEFAULT)
        self.app.log(f"Pruned {len(pruned)} old CoPOS backup(s)")
        self.status_label.setText(f"Pruned {len(pruned)} old backup(s)")
        notify(self, f"Pruned {len(pruned)} old backup(s)", "info")
        self.refresh()
        return pruned


__all__ = ["MappingDialog", "BackupsDialog"]
