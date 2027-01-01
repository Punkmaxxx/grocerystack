"""Shared Mapping Registry tab for the PySide6 CoPOS Bridge (local registry file)."""
from __future__ import annotations

import json
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLineEdit,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from suiteqt.widgets import button, label
from qt_widgets import panel
import qt_logic as ql


def _set_table(table: QTableWidget, headers: list[str], rows: list[list]) -> None:
    table.clear()
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setRowCount(len(rows))
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            item = QTableWidgetItem("" if value is None else str(value))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(r, c, item)
    table.resizeColumnsToContents()


class RegistryTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._build_ui()

    def _mapping(self):
        app = self.app
        if getattr(app, "mapping", None) is None:
            if hasattr(app, "export_tab"):
                return app.export_tab.sync_mapping_config()
            app.mapping = ql.tr.MappingConfig(getattr(app, "mapping_path", None))
        return app.mapping

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        cfg = panel()
        cl = QVBoxLayout(cfg)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.addWidget(label(
            "Shared Mapping Registry — category mapping (Export tab), aisle/location map, "
            "PLU alias registry and field provenance stored in the local mapping JSON. "
            "Same registry schema as the web bridge cloud registry; use Export/Import JSON to move it. "
            "CoPOS has no working inventory; Barcode Inventory owns real-world counts.", "muted", wrap=True))
        row = QHBoxLayout()
        row.addWidget(button("Refresh", self.render, "primary"))
        row.addWidget(button("Import registry JSON…", self._import_dialog))
        row.addWidget(button("Export registry JSON…", self._export_dialog))
        row.addStretch(1)
        cl.addLayout(row)
        self.summary = label("", "subtitle", wrap=True)
        cl.addWidget(self.summary)
        self.status = label("Registry: ready.", "muted", wrap=True)
        cl.addWidget(self.status)
        root.addWidget(cfg)

        # Locations
        loc_card = panel()
        ll = QVBoxLayout(loc_card)
        ll.setContentsMargins(10, 8, 10, 8)
        ll.addWidget(label("Aisle / location map (Barcode Inventory aisle → CoPOS department/location)", "sectionTitle"))
        f = QHBoxLayout()
        self.loc_slug = QLineEdit(); self.loc_slug.setPlaceholderText("db_slug (e.g. produce)"); self.loc_slug.setMaximumWidth(150)
        self.loc_label = QLineEdit(); self.loc_label.setPlaceholderText("label"); self.loc_label.setMaximumWidth(140)
        self.loc_dept = QLineEdit(); self.loc_dept.setPlaceholderText("CoPOS dept"); self.loc_dept.setMaximumWidth(80)
        self.loc_location = QLineEdit(); self.loc_location.setPlaceholderText("CoPOS location"); self.loc_location.setMaximumWidth(120)
        self.loc_note = QLineEdit(); self.loc_note.setPlaceholderText("note")
        f.addWidget(self.loc_slug); f.addWidget(self.loc_label); f.addWidget(self.loc_dept)
        f.addWidget(self.loc_location); f.addWidget(self.loc_note)
        f.addWidget(button("Add / save location", self._add_location, "primary"))
        f.addWidget(button("Remove selected", self._remove_selected_location))
        ll.addLayout(f)
        self.loc_table = QTableWidget()
        self.loc_table.setColumnCount(6)
        self.loc_table.setHorizontalHeaderLabels(["DB slug", "Label", "CoPOS dept", "CoPOS location", "Note", "Active"])
        self.loc_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.loc_table.setMaximumHeight(150)
        ll.addWidget(self.loc_table)
        root.addWidget(loc_card)

        # Aliases
        alias_card = panel()
        al = QVBoxLayout(alias_card)
        al.setContentsMargins(10, 8, 10, 8)
        al.addWidget(label("PLU / alias registry (canonical key ↔ alias code used by matching)", "sectionTitle"))
        f2 = QHBoxLayout()
        self.alias_canonical = QLineEdit(); self.alias_canonical.setPlaceholderText("canonical key / UPC"); self.alias_canonical.setMaximumWidth(200)
        self.alias_code = QLineEdit(); self.alias_code.setPlaceholderText("alias code"); self.alias_code.setMaximumWidth(120)
        self.alias_kind = QComboBox(); self.alias_kind.addItems(["plu", "alt_code", "upc", "gtin", "vendor"]); self.alias_kind.setMaximumWidth(100)
        self.alias_label = QLineEdit(); self.alias_label.setPlaceholderText("label"); self.alias_label.setMaximumWidth(140)
        self.alias_note = QLineEdit(); self.alias_note.setPlaceholderText("note")
        f2.addWidget(self.alias_canonical); f2.addWidget(self.alias_code); f2.addWidget(self.alias_kind)
        f2.addWidget(self.alias_label); f2.addWidget(self.alias_note)
        f2.addWidget(button("Add / save alias", self._add_alias, "primary"))
        f2.addWidget(button("Remove selected", self._remove_selected_alias))
        al.addLayout(f2)
        self.alias_table = QTableWidget()
        self.alias_table.setColumnCount(6)
        self.alias_table.setHorizontalHeaderLabels(["Canonical key", "Alias code", "Kind", "Label", "Note", "Active"])
        self.alias_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.alias_table.setMaximumHeight(150)
        al.addWidget(self.alias_table)
        root.addWidget(alias_card)

        # Provenance
        prov_card = panel()
        pl = QVBoxLayout(prov_card)
        pl.setContentsMargins(10, 8, 10, 8)
        pl.addWidget(label("Field provenance (where a field value came from)", "sectionTitle"))
        f3 = QHBoxLayout()
        self.prov_type = QComboBox(); self.prov_type.addItems(["product", "category", "location", "other"]); self.prov_type.setMaximumWidth(100)
        self.prov_key = QLineEdit(); self.prov_key.setPlaceholderText("entity key / UPC"); self.prov_key.setMaximumWidth(180)
        self.prov_field = QLineEdit(); self.prov_field.setPlaceholderText("field"); self.prov_field.setMaximumWidth(110)
        self.prov_value = QLineEdit(); self.prov_value.setPlaceholderText("value"); self.prov_value.setMaximumWidth(110)
        self.prov_source = QLineEdit(); self.prov_source.setPlaceholderText("source system"); self.prov_source.setMaximumWidth(140)
        self.prov_ref = QLineEdit(); self.prov_ref.setPlaceholderText("source ref")
        f3.addWidget(self.prov_type); f3.addWidget(self.prov_key); f3.addWidget(self.prov_field)
        f3.addWidget(self.prov_value); f3.addWidget(self.prov_source); f3.addWidget(self.prov_ref)
        f3.addWidget(button("Add provenance", self._add_provenance, "primary"))
        f3.addWidget(button("Remove selected", self._remove_selected_provenance))
        pl.addLayout(f3)
        self.prov_table = QTableWidget()
        self.prov_table.setColumnCount(9)
        self.prov_table.setHorizontalHeaderLabels(["Updated", "Entity", "Key", "Field", "Value", "Source", "Ref", "Confidence", "By"])
        self.prov_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        pl.addWidget(self.prov_table, 1)
        root.addWidget(prov_card, 1)

    def render(self):
        mapping = self._mapping()
        snap = ql.mr.registry_snapshot(mapping)
        d = snap["defaults"]
        self.summary.setText(
            f"Registry {os.path.abspath(mapping.path)} · Categories {len(snap['categories'])} · "
            f"Locations {len(snap['locations'])} · PLU aliases {len(snap['plu_aliases'])} · "
            f"Provenance {len(snap['field_provenance'])} · default dept {d.get('default_department')} / "
            f"vendor {d.get('default_vendor')} / margin {d.get('default_margin')}")
        locs = sorted(snap["locations"].values(), key=lambda x: x["db_slug"])
        _set_table(self.loc_table, ["DB slug", "Label", "CoPOS dept", "CoPOS location", "Note", "Active"],
                   [[x["db_slug"], x["db_label"], x["copos_department"], x["copos_location"], x["note"],
                     "Y" if x["active"] else "N"] for x in locs])
        aliases = sorted(snap["plu_aliases"], key=lambda x: (x["canonical_key"], x["alias_code"]))
        _set_table(self.alias_table, ["Canonical key", "Alias code", "Kind", "Label", "Note", "Active"],
                   [[a["canonical_key"], a["alias_code"], a["alias_kind"], a["label"], a["note"],
                     "Y" if a["active"] else "N"] for a in aliases])
        prov = snap["field_provenance"]
        _set_table(self.prov_table, ["Updated", "Entity", "Key", "Field", "Value", "Source", "Ref", "Confidence", "By"],
                   [[p["updated_at"], p["entity_type"], p["entity_key"], p["field_name"], p["value"],
                     p["source_system"], p["source_ref"], f"{p['confidence']:.2f}", p["updated_by"]] for p in prov])
        return snap

    def _done(self, msg):
        self.app.log(msg)
        self.status.setText(msg)
        self.render()
        if hasattr(self.app, "reload_export_preview"):
            self.app.reload_export_preview()

    def add_location(self, slug=None, label="", copos_department="1", copos_location="", note="", active=True):
        mapping = self._mapping()
        cur = ql.mr.set_location(mapping, slug or self.loc_slug.text().strip(),
                                 {"db_label": label or self.loc_label.text(), "copos_department": copos_department or self.loc_dept.text() or "1",
                                  "copos_location": copos_location or self.loc_location.text(), "note": note or self.loc_note.text()},
                                 active=active, save=True)
        return cur

    def _add_location(self):
        try:
            cur = self.add_location()
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR adding location: {exc}"); self.status.setText(str(exc)); return
        self._done(f"Saved location mapping {cur['db_slug']}")

    def remove_location(self, slug):
        mapping = self._mapping()
        cur = ql.mr.set_location(mapping, slug, active=False, save=True)
        return cur

    def _remove_selected_location(self):
        rows = self.loc_table.selectionModel().selectedRows() if self.loc_table.selectionModel() else []
        if not rows:
            return
        slug = self.loc_table.item(rows[0].row(), 0).text()
        self.remove_location(slug)
        self._done(f"Removed location mapping {slug}")

    def add_alias(self, canonical=None, alias=None, alias_kind=None, label="", note="", active=True):
        mapping = self._mapping()
        return ql.mr.add_alias(mapping, canonical or self.alias_canonical.text().strip(),
                               alias or self.alias_code.text().strip(),
                               alias_kind=alias_kind or self.alias_kind.currentText(),
                               label=label or self.alias_label.text(), note=note or self.alias_note.text(),
                               active=active, save=True)

    def _add_alias(self):
        try:
            e = self.add_alias()
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR adding alias: {exc}"); self.status.setText(str(exc)); return
        self._done(f"Saved alias {e['canonical_key']} ↔ {e['alias_code']}")

    def remove_alias(self, canonical, alias):
        mapping = self._mapping()
        return ql.mr.remove_alias(mapping, canonical, alias, save=True)

    def _remove_selected_alias(self):
        rows = self.alias_table.selectionModel().selectedRows() if self.alias_table.selectionModel() else []
        if not rows:
            return
        r = rows[0].row()
        canonical = self.alias_table.item(r, 0).text(); alias = self.alias_table.item(r, 1).text()
        self.remove_alias(canonical, alias)
        self._done(f"Removed alias {canonical} ↔ {alias}")

    def add_provenance(self, entity_type=None, entity_key=None, field=None, value="", source=None, source_ref="", confidence=1.0, actor="Registry"):
        mapping = self._mapping()
        return ql.mr.record_provenance(
            mapping, entity_type or self.prov_type.currentText(),
            entity_key or self.prov_key.text().strip(), field or self.prov_field.text().strip(),
            value or self.prov_value.text(), source or self.prov_source.text().strip(),
            source_ref or self.prov_ref.text(), confidence, actor=actor, save=True)

    def _add_provenance(self):
        try:
            e = self.add_provenance()
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR adding provenance: {exc}"); self.status.setText(str(exc)); return
        self._done(f"Saved provenance {e['entity_key']}.{e['field_name']}")

    def _remove_selected_provenance(self):
        mapping = self._mapping()
        rows = self.prov_table.selectionModel().selectedRows() if self.prov_table.selectionModel() else []
        if not rows:
            return
        r = rows[0].row()
        key = (self.prov_table.item(r, 1).text(), self.prov_table.item(r, 2).text(),
               self.prov_table.item(r, 3).text(), self.prov_table.item(r, 5).text(),
               self.prov_table.item(r, 6).text())
        data = ql.mr.ensure_registry(mapping)
        out = []
        removed = 0
        for cur in data.get("field_provenance") or []:
            e = ql.mr.normalize_provenance(cur)
            if (e["entity_type"], e["entity_key"], e["field_name"], e["source_system"], e["source_ref"]) == key:
                removed += 1
                continue
            out.append(e)
        data["field_provenance"] = out
        mapping.save()
        self._done(f"Removed {removed} provenance record(s)")

    def export_registry(self, path=None):
        mapping = self._mapping()
        snap = ql.mr.registry_snapshot(mapping)
        out = path or os.path.join(os.getcwd(), "mapping-registry.json")
        if os.path.isdir(out) or not str(out).lower().endswith(".json"):
            out = os.path.join(str(out), "mapping-registry.json")
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, indent=2)
            fh.write("\n")
        msg = f"Wrote registry JSON {out} ({len(snap['categories'])} categories, {len(snap['locations'])} locations, {len(snap['plu_aliases'])} aliases, {len(snap['field_provenance'])} provenance)"
        self.app.log(msg); self.status.setText(msg)
        return {"file": os.path.abspath(out), "categories": len(snap["categories"]),
                "locations": len(snap["locations"]), "plu_aliases": len(snap["plu_aliases"]),
                "field_provenance": len(snap["field_provenance"])}

    def _export_dialog(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export mapping registry JSON", os.path.join(os.getcwd(), "mapping-registry.json"),
            "JSON files (*.json);;All files (*)")
        if path:
            return self.export_registry(path)
        return None

    def import_registry(self, path, mode="merge"):
        mapping = self._mapping()
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        counts = ql.mr.import_registry(mapping, data, mode=mode, save=True)
        self._done(f"Imported registry {path}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
        return counts

    def _import_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import mapping registry JSON", os.getcwd(), "JSON files (*.json);;All files (*)")
        if path:
            try:
                return self.import_registry(path)
            except Exception as exc:  # noqa: BLE001
                self.app.log(f"ERROR importing registry: {exc}"); self.status.setText(str(exc))
        return None
