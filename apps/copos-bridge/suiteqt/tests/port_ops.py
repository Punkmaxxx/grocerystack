#!/usr/bin/env python3
"""Subprocess worker for cross-app integration tests.

Each scenario runs in its own process so the ports' generic module names
(``app``, ``models``, ``dialogs``, ``bridge`` …) never collide on sys.path.
Usage: ``port_ops.py <scenario> <tmpdir>`` — prints one JSON object on stdout.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# Valid synthetic GTIN-13 (private 999 prefix — not a real store product).
def _gtin13(prefix12: str) -> str:
    digits = [int(c) for c in prefix12]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits)))
    return prefix12 + str((10 - total % 10) % 10)


UPC = _gtin13("999000200001")


def _jsonable(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    try:
        return dict(value)  # sqlite3.Row
    except Exception:
        return str(value)


_APP_PACKAGES = {
    "inventory": ("inventory", "inventory_qt"),
    "spoilage": ("spoilage", "spoilage_qt"),
    "copos_bridge": ("copos_bridge", "copos_bridge_qt"),
    "copos_sim": ("copos_sim", "copos_sim_qt"),
}


def _ensure_repo_app(name: str) -> Path:
    from suiteqt.upstream import repo_dir
    repo_key, package = _APP_PACKAGES[name]
    app_dir = repo_dir(repo_key) / package
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    return app_dir


def inventory_setup(tmp: Path) -> dict:
    """Create an aisle database with a synthetic product via the inventory port."""
    _ensure_repo_app("inventory")
    from PySide6.QtWidgets import QApplication
    from suiteqt.theme import apply_theme
    from app import InventoryMainWindow

    qt = QApplication.instance() or QApplication([])
    apply_theme(qt)
    dbdir = tmp / "databases"
    dbdir.mkdir(parents=True, exist_ok=True)
    opened: list[tuple[str, dict]] = []

    def open_link(link, info):
        opened.append((link, dict(info)))
        return True, "captured for test"

    w = InventoryMainWindow(
        databases_dir=str(dbdir), spoilage_db_path=str(tmp / "spoilage.db"),
        offline=True, open_link_callback=open_link)
    try:
        created_ok, created_label = w.create_database("Dairy")
        ok, row = w.manual_add_product({
            "upc": UPC, "title": "Integration Milk", "brand": "TestFarm",
            "vendor": "TestVendor", "category": "Dairy", "size": "1 gal",
            "srp": 3.49, "cost": 1.20, "quantity_on_hand": 0,
            "shelf_stock": 0, "back_stock": 0,
        })
        row = row if isinstance(row, dict) else (w.db.get(UPC) or {})
        return {
            "created_ok": created_ok, "label": created_label,
            "db_path": str(w.db_path), "upc": UPC,
            "add_ok": bool(ok), "title": row.get("title"),
            "quantity_on_hand": row.get("quantity_on_hand"),
        }
    finally:
        w.prepare_close()
        w.close()
        qt.processEvents()


def bridge_export_amend(tmp: Path) -> dict:
    """Export the inventory DBs to CoPOS files, then amend them into a CoPOS DB."""
    _ensure_repo_app("copos_bridge")
    from PySide6.QtWidgets import QApplication
    from suiteqt.theme import apply_theme
    from suiteqt.upstream import add_repo
    from app import BridgeApp
    import qt_logic as ql

    qt = QApplication.instance() or QApplication([])
    apply_theme(qt)
    bdir = tmp / "databases"
    copos_db = tmp / "copos.db"
    add_repo("copos_sim")  # for the upstream CoPOSSim data layer only
    import copos_sim_db
    seed = copos_sim_db.CoPOSSim(str(copos_db))
    try:
        seed.save_category({"code": "DAI", "description": "Dairy", "food_item": "Y",
                            "random_weight": "N", "margin": "30"})
    finally:
        seed.close()

    app = BridgeApp(barcode_dir=str(bdir), mapping_path=str(tmp / "mapping.json"),
                    store_path=str(tmp / "store.db"), copos_db=str(copos_db),
                    data_dir=str(tmp / "bridge-data"))
    app.ask_yes_no = lambda *_: True
    app.show_info = lambda *_: None
    app.show_warning = lambda *_: None
    app.show_error = lambda *_: None
    try:
        app.export_tab.set_mapping_entry(
            "Dairy", code="DAI", description="Dairy", department="1",
            random_weight="N", margin="30")
        manifest = app.export_tab.generate_export(str(tmp / "out"), prefix="001")
        if manifest.get("error"):
            return {"export_error": manifest["error"]}
        files = {k: str(v) for k, v in manifest["files"].items()
                 if k in ("categories", "items", "pricing")}
        items_text = Path(files["items"]).read_text(encoding="utf-8", errors="replace")
        out = {
            "files": files,
            "items_contains_upc": UPC in items_text,
            "summary": _jsonable(manifest.get("summary")),
        }
        atab = app.amend_tab
        out["amend_available"] = bool(atab.available)
        if not atab.available:
            return out
        atab.db_edit.setText(str(copos_db))
        atab.allow_new_cb.setChecked(True)
        atab.set_amend_file(files["items"])
        plan = atab.preview_amend()
        out["plan_counts"] = _jsonable(plan.get("counts") if plan else None)
        if plan:
            atab.amend_ack_var.set(True)
            res = atab.apply_amend_clicked() or {}
            out["amend_res"] = {k: _jsonable(res.get(k)) for k in
                                ("error", "added", "updated", "backup_id") if k in res}
        target = copos_sim_db.CoPOSSim(str(copos_db))
        try:
            item = target.find_item(UPC)
            out["item_after_amend"] = _jsonable(item)
        finally:
            target.close()
        return out
    finally:
        app.close()
        qt.processEvents()


def copos_sim_check(tmp: Path) -> dict:
    """Read + ring the item amended into the CoPOS DB via the simulator port."""
    _ensure_repo_app("copos_sim")
    from PySide6.QtWidgets import QApplication
    from app import CoposMainWindow
    from copos_style import apply_copos_theme

    qt = QApplication.instance() or QApplication([])
    apply_copos_theme(qt)
    win = CoposMainWindow(db_path=str(tmp / "copos.db"), today="2026-12-15",
                          confirm_fn=lambda *_: True)
    try:
        win.show_items()          # item must show up in the amended CoPOS catalog
        win.show_register()       # register widgets (code/qty/price) live on this screen
        line = win.ring_item(UPC, "1")
        sale = win.tender_sale("cash") if line else None
        item = win.sim_db.find_item(UPC)
        item_d = dict(item) if item is not None else {}
        return {
            "ring_line": _jsonable(line),
            "sale_ok": bool(sale),
            "sale_total": sale.get("total_sale") if sale else None,
            "item_description": item_d.get("description"),
            "item_srp": item_d.get("unit_srp"),
            "status": win.status_text,
        }
    finally:
        win.close()
        qt.processEvents()


def spoil_inventory_setup(tmp: Path) -> dict:
    """Spoilage port logs delivery lots; parity must mirror onto the inventory DB."""
    _ensure_repo_app("spoilage")
    from PySide6.QtWidgets import QApplication
    from suiteqt.theme import apply_theme
    from app import SpoilageMainWindow

    qt = QApplication.instance() or QApplication([])
    apply_theme(qt)
    w = SpoilageMainWindow(
        store_path=str(tmp / "spoilage.db"), reference_dir=str(tmp / "databases"),
        parity=True, mail_config_path=str(tmp / "mail.json"),
        sync_config_path=str(tmp / "sync.json"),
        workflow_session_path=str(tmp / "workflow-session.json"),
        auto_timer=False)
    try:
        product = w.catalog.lookup(UPC)
        if not product:
            return {"error": "reference catalog did not find the inventory product"}
        ok1, rec1 = w.save_entry(product, None, "2027-01-10", 5, "shelf")
        ok2, rec2 = w.save_entry(product, None, "2027-01-10", 2, "backstock")
        # Same parity mirror the delivery dialogs call after saving an entry.
        parity = w._sync_inventory_stock(UPC, product.get("source") or "", log=True)
        stock = w.store.stock_by_location(UPC)
        return {
            "source": product.get("source"), "title": product.get("title"),
            "saved": [ok1, ok2],
            "stock": _jsonable(stock),
            "parity": _jsonable(parity),
        }
    finally:
        w.close()
        qt.processEvents()


def inventory_verify_and_override(tmp: Path) -> dict:
    """Inventory port reads spoilage dated stock + applies an audit override."""
    _ensure_repo_app("inventory")
    from PySide6.QtWidgets import QApplication
    from suiteqt.theme import apply_theme
    from app import InventoryMainWindow
    from dialogs import InventoryAuditDialog

    qt = QApplication.instance() or QApplication([])
    apply_theme(qt)
    captured: list[tuple[str, dict]] = []

    def open_link(link, info):
        captured.append((link, dict(info)))
        return True, "captured for test"

    w = InventoryMainWindow(
        databases_dir=str(tmp / "databases"), spoilage_db_path=str(tmp / "spoilage.db"),
        offline=True, label="Dairy", open_link_callback=open_link)
    try:
        row = w.db.get(UPC) or {}
        sp = w._spoilage_stock_for(UPC)
        before = {"shelf_stock": row.get("shelf_stock"),
                  "back_stock": row.get("back_stock"),
                  "quantity_on_hand": row.get("quantity_on_hand")}
        dlg = InventoryAuditDialog(w, UPC, row, spoilage=sp)
        dlg.qty_edit.setText("9")
        reviewed = dlg._review("enter")
        confirm_text = dlg.confirm_summary_label.text()
        dlg._confirm_override()
        row2 = w.db.get(UPC) or {}
        after = {"shelf_stock": row2.get("shelf_stock"),
                 "back_stock": row2.get("back_stock"),
                 "quantity_on_hand": row2.get("quantity_on_hand")}
        prompt = dlg.spoilage_prompt_label.text()
        stage_after = dlg.stage
        closed_after = bool(dlg._closed)
        sp_after = w._spoilage_stock_for(UPC)
        if not dlg._closed:
            dlg._open_spoilage_check()
        link, info = captured[0] if captured else ("", {})
        return {
            "before": before, "spoilage_stock": _jsonable(sp),
            "reviewed": bool(reviewed), "confirm_text": confirm_text,
            "after": after, "prompt": prompt, "spoilage_after": _jsonable(sp_after),
            "stage_after": stage_after, "closed_after": closed_after,
            "link": link, "args": _jsonable(info.get("args")),
            "link_info": _jsonable(info),
        }
    finally:
        w.prepare_close()
        w.close()
        qt.processEvents()


SCENARIOS = {
    "inventory_setup": inventory_setup,
    "bridge_export_amend": bridge_export_amend,
    "copos_sim_check": copos_sim_check,
    "spoil_inventory_setup": spoil_inventory_setup,
    "inventory_verify_and_override": inventory_verify_and_override,
}


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in SCENARIOS:
        print(f"usage: {sys.argv[0]} <{'|'.join(SCENARIOS)}> <tmpdir>", file=sys.stderr)
        return 2
    result = SCENARIOS[sys.argv[1]](Path(sys.argv[2]))
    print(json.dumps(_jsonable(result)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
