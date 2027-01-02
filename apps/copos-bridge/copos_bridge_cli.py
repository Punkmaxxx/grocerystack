#!/usr/bin/env python3
"""copos-bridge CLI - translate between local barcode-inventory data and CoPOS.

Examples
--------
    python3 copos_bridge_cli.py status
    python3 copos_bridge_cli.py export --out ./copos-out
    python3 copos_bridge_cli.py classify ITEMS001.TXT
    python3 copos_bridge_cli.py import-items ITEMS001.TXT ITMCAT.TXT --apply
    python3 copos_bridge_cli.py import-tlog tx122526.txt
    python3 copos_bridge_cli.py import-counts IN202612.TXT --apply
    python3 copos_bridge_cli.py report
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backups as bk
import copos_formats as fmt
import daily_movement as dm
import daily_close as dc
import sell_by as sbr
import count_reconcile as cr
import price_sync as ps
import mapping_registry as mr
import dq_inbox as dq
import ops_ledger as ol
import scenario_lab as sl
import replenishment as rp
import analytics as an
import translator as tr
from store import BridgeStore


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _store(args) -> BridgeStore:
    return BridgeStore(args.store or tr.default_store_path())


def _barcode_dir(args) -> str:
    return args.barcode_dir or tr.default_barcode_dir()


def _spoilage_db(args) -> str:
    explicit = getattr(args, "spoilage_db", None)
    if explicit:
        return os.path.abspath(os.path.expanduser(str(explicit)))
    env = os.environ.get("SPOILAGE_STORE")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    sibling = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "spoilage-tracker", "spoilage.db")
    return sibling


def cmd_import_daily_movement(args) -> int:
    """Import + preview/apply CoPOS Option 3.21 daily sales/spoilage reports."""
    store = _store(args)
    try:
        imported = []
        for path in args.files:
            res = tr.import_daily_movement_file(path, store)
            imported.append(res)
            print(f"{os.path.basename(path)} → daily movement {res['period_start']} → "
                  f"{res['period_end']}: {res['parsed']} row(s), "
                  f"Qty Sold {res['qty_sold']:g}, Qty Spoiled {res['qty_spoiled']:g}")
        bdir = _barcode_dir(args)
        catalog = tr.load_local_catalog(bdir)
        try:
            scope = tr.resolve_database_scope(catalog, getattr(args, "db_scope", None))
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        preview = dm.build_daily_movement_preview(
            store, catalog, db_slugs=scope, period_end=getattr(args, "date", None),
            spoilage_path=_spoilage_db(args),
            add_new_default=not getattr(args, "no_default_new", False),
            catalog_all=catalog)
        t = preview["totals"]
        print(f"Daily movement {preview['period_start']} → {preview['period_end']}: "
              f"rows {t['rows']} · matched {t['matched']} · not found {t['not_found']}")
        print(f"  Qty Sold {t['qty_sold']:g} (matched {t['matched_qty_sold']:g}) · "
              f"Qty Spoiled {t['qty_spoiled']:g} (matched {t['matched_qty_spoiled']:g})")
        print(f"  Inventory: {t['updates']} row(s) to change, {t['unchanged']} already applied · "
              f"{t['stock_units_before']} → {t['stock_units_after']} units "
              f"(−{t['stock_sales_units']} sales, −{t['stock_spoiled_units']} spoilage)")
        if t.get("default_new"):
            print(f"  New items → Default database: {t['default_new']} UPC(s) will be added "
                  f"automatically for manual sorting")
        elif getattr(args, "no_default_new", False):
            print("  New items → Default database: disabled (--no-default-new)")
        print(f"  Spoilage marker(s): {len(preview['markers'])} UPC(s) · "
              f"db available: {preview['spoilage_available']} ({preview['spoilage_path']})")
        if t.get("negative_rows"):
            print(f"  Negative stock exposed: {t['negative_rows']} row(s), "
                  f"{t['negative_units']} units (not clamped to 0)")
        top = preview.get("top_products") or []
        if top:
            print("  Top 10 products by Qty Sold:")
            for item in top:
                stock_txt = ""
                if item.get("matched") and item.get("target_qty") is not None:
                    stock_txt = f" · stock {item.get('current_qty')} → {item.get('target_qty')}"
                print(f"   {item['rank']:>2}. {item['code']:<16} "
                      f"{str(item.get('description') or '')[:44]:<44} "
                      f"sold {item.get('qty_sold', 0):g}, spoiled {item.get('qty_spoiled', 0):g}"
                      f"{stock_txt}{'' if item.get('matched') else '  [not found]'}")
        if args.verbose or not args.apply:
            for e in preview["entries"][:80]:
                if e["status"] == "not_found":
                    continue
                loc = e.get("local") or {}
                print(f"  {e['code']:<16} {loc.get('db', ''):<22} "
                      f"qty {e['current_qty']} → {e['target_qty']} "
                      f"(sold {e['delta_sold_units']:+d}, spoiled {e['delta_spoiled_units']:+d})"
                      f"{'  [unchanged]' if e['status'] == 'unchanged' else ''}")
        result = None
        if args.apply:
            result = dm.apply_daily_movement(
                preview, store, bdir, spoilage_path=_spoilage_db(args),
                source_files=list(args.files), actor="copos-bridge CLI")
            print(f"Applied daily movement: {result['updated']} inventory row(s) updated, "
                  f"{result.get('default_added', 0)} new item(s) added to Default, "
                  f"{result['spoilage_reconciled']} spoilage lot set(s) reconciled, "
                  f"{result['spoilage_markers']} marker change(s); "
                  f"{result.get('negative', 0)} negative stock row(s); backup {result['backup_dir']}")
        if args.json:
            _print_json({"imported": imported, "preview": preview,
                         **({"applied": result} if result is not None else {})})
        return 0
    except (ValueError, FileNotFoundError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}")
        return 2
    finally:
        store.close()


def _copos_db(args) -> str:
    return dc.resolve_copos_db_path(getattr(args, "copos_db", None))


def cmd_daily_close(args) -> int:
    """Daily Close: pull CoPOS sales/report -> preview/apply + spoil reconciliation."""
    store = _store(args)
    try:
        bdir = _barcode_dir(args)
        catalog = tr.load_local_catalog(bdir)
        try:
            scope = tr.resolve_database_scope(catalog, getattr(args, "db_scope", None))
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        spoilage_path = _spoilage_db(args)
        date_from = getattr(args, "from_date", None) or getattr(args, "date", None)
        date_to = getattr(args, "to_date", None) or getattr(args, "date", None)
        source = "file" if (getattr(args, "files", None) or getattr(args, "source", None) == "file") else "copos-db"
        if source == "file":
            files = list(getattr(args, "files", None) or [])
            if not files:
                print("ERROR: --source file needs one or more Option 3.21 report files.")
                return 2
            imported = []
            for path in files:
                res = tr.import_daily_movement_file(path, store)
                imported.append(res)
                print(f"{os.path.basename(path)} → daily movement {res['period_start']} → "
                      f"{res['period_end']}: {res['parsed']} row(s), "
                      f"Qty Sold {res['qty_sold']:g}, Qty Spoiled {res['qty_spoiled']:g}")
            preview = dm.build_daily_movement_preview(
                store, catalog, db_slugs=scope, period_end=date_to or date_from,
                spoilage_path=spoilage_path,
                add_new_default=not getattr(args, "no_default_new", False),
                catalog_all=catalog)
            preview["source"] = "file"
            dc.attach_reconciliation(preview, spoilage_path, store)
            source_files = files
        else:
            imported = []
            preview = dc.build_daily_close_preview(
                store, catalog, _copos_db(args),
                period_start=date_from, period_end=date_to, db_slugs=scope,
                spoilage_path=spoilage_path,
                add_new_default=not getattr(args, "no_default_new", False),
                catalog_all=catalog)
            source_files = [preview.get("source_file") or "copos-db"]
        t = preview["totals"]
        print(f"Daily close [{preview.get('source', source)}] "
              f"{preview['period_start']} → {preview['period_end']}: "
              f"rows {t['rows']} · matched {t['matched']} · not found {t['not_found']}")
        print(f"  Qty Sold {t['qty_sold']:g} (matched {t['matched_qty_sold']:g}) · "
              f"Qty Spoiled {t['qty_spoiled']:g} (matched {t['matched_qty_spoiled']:g})")
        print(f"  Inventory: {t['updates']} row(s) to change, {t['unchanged']} already applied · "
              f"{t['stock_units_before']} → {t['stock_units_after']} units "
              f"(−{t['stock_sales_units']} sales, −{t['stock_spoiled_units']} spoilage)")
        if t.get("default_new"):
            print(f"  New items → Default database: {t['default_new']} UPC(s) will be added "
                  f"automatically for manual sorting")
        if t.get("negative_rows"):
            print(f"  Negative stock exposed: {t['negative_rows']} row(s), "
                  f"{t['negative_units']} units (not clamped to 0)")
        rec = preview.get("spoilage_reconciliation") or {}
        if rec:
            print(dc.reconciliation_text(rec).rstrip())
        top = preview.get("top_products") or []
        if top:
            print("  Top 10 products by Qty Sold:")
            for item in top:
                stock_txt = ""
                if item.get("matched") and item.get("target_qty") is not None:
                    stock_txt = f" · stock {item.get('current_qty')} → {item.get('target_qty')}"
                print(f"   {item['rank']:>2}. {item['code']:<16} "
                      f"{str(item.get('description') or '')[:44]:<44} "
                      f"sold {item.get('qty_sold', 0):g}, spoiled {item.get('qty_spoiled', 0):g}"
                      f"{stock_txt}{'' if item.get('matched') else '  [not found]'}")
        if getattr(args, "verbose", False) or not args.apply:
            for e in preview["entries"][:80]:
                if e["status"] == "not_found":
                    continue
                loc = e.get("local") or {}
                print(f"  {e['code']:<16} {loc.get('db', ''):<22} "
                      f"qty {e['current_qty']} → {e['target_qty']} "
                      f"(sold {e['delta_sold_units']:+d}, spoiled {e['delta_spoiled_units']:+d})"
                      f"{'  [unchanged]' if e['status'] == 'unchanged' else ''}")
        result = None
        if args.apply:
            result = dc.apply_daily_close(
                preview, store, bdir, spoilage_path=spoilage_path,
                actor="copos-bridge CLI Daily Close")
            print(f"Applied daily close: {result['updated']} inventory row(s) updated, "
                  f"{result.get('default_added', 0)} new item(s) added to Default, "
                  f"{result['spoilage_reconciled']} spoilage lot set(s) reconciled, "
                  f"{result['spoilage_markers']} marker change(s); "
                  f"{result.get('negative', 0)} negative stock row(s); backup {result['backup_dir']}")
        if args.json:
            _print_json({"source": preview.get("source"), "imported": imported,
                         "preview": preview,
                         **({"applied": result} if result is not None else {})})
        return 0
    except (ValueError, FileNotFoundError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}")
        return 2
    finally:
        store.close()


def cmd_sell_by(args) -> int:
    """Read-only sell-by risk / replenishment report across the three systems."""
    store = _store(args)
    try:
        catalog = tr.load_local_catalog(_barcode_dir(args))
        mapping = tr.MappingConfig(getattr(args, "mapping", None) or tr.default_mapping_path())
        result = sbr.build_sell_by_risk(
            catalog, _copos_db(args), _spoilage_db(args),
            today=getattr(args, "today", None), window_days=getattr(args, "days", 14),
            limit=getattr(args, "limit", 100), store=store, mapping=mapping)
        if args.json:
            _print_json(result)
        else:
            print(sbr.sell_by_risk_text(result, max_rows=min(int(getattr(args, "limit", 40) or 40), 80)))
        return 0
    except (ValueError, FileNotFoundError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}")
        return 2
    finally:
        store.close()


def cmd_count_reconcile(args) -> int:
    store = _store(args)
    try:
        bdir = _barcode_dir(args)
        catalog = tr.load_local_catalog(bdir)
        try:
            scope = tr.resolve_database_scope(catalog, getattr(args, "db_scope", None))
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        spoilage_path = _spoilage_db(args)
        staged = []
        if getattr(args, "files", None):
            for path in args.files:
                res = tr.import_counts_file(path, store)
                staged.append(res)
                print(f"{os.path.basename(path)} → counts {res['count_month']}: {res['parsed']} row(s)")
        elif not getattr(args, "staged", False):
            try:
                res = cr.stage_counts_from_copos_db(store, _copos_db(args), month=getattr(args, "month", None))
                staged.append(res)
                print(f"CoPOS simulator counts {res['count_month']}: {res['parsed']} row(s)")
            except (ValueError, FileNotFoundError) as exc:
                print(f"ERROR: {exc}")
                return 2
        reason_map = {}
        if getattr(args, "reason_map", None):
            with open(args.reason_map, "r", encoding="utf-8") as fh:
                reason_map = json.load(fh)
        global_reason = getattr(args, "reason", None)
        if global_reason:
            if global_reason not in cr.REASON_CODES:
                print("ERROR: unknown reason code: " + global_reason + " (choices: " +
                      ", ".join(sorted(cr.REASON_CODES)) + ")")
                return 2
        mapping = tr.MappingConfig(getattr(args, "mapping", None) or tr.default_mapping_path())
        rec = cr.reconcile_counts(store, catalog, spoilage_path=spoilage_path,
                                  count_month=getattr(args, "month", None),
                                  db_slugs=scope, reason_map=reason_map, mapping=mapping)
        if global_reason:
            for e in rec["entries"]:
                if e.get("status") == "variance" and e.get("variance", 0) != 0 and not e.get("reason"):
                    e["reason"] = global_reason
                    e["reason_label"] = cr.REASON_LABELS.get(global_reason, global_reason)
            summary = rec["summary"]
            summary["missing_reason"] = sum(1 for e in rec["entries"]
                                            if e.get("status") == "variance" and not e.get("reason"))
            summary["ready_to_apply"] = summary["missing_reason"] == 0
        s = rec["summary"]
        print(f"Count reconciliation {rec['count_month']}: matched {s['matched']}, "
              f"not found {s['not_found']}, variance {s['variance_rows']} "
              f"(short {s['variance_short']}, over {s['variance_over']}), "
              f"Spoilage parity mismatch {s['spoilage_mismatches']}, "
              f"missing reasons {s['missing_reason']}")
        print(cr.reconciliation_text(rec, max_rows=80).rstrip())
        result = None
        if args.apply:
            if s["missing_reason"]:
                print("ERROR: variance reason required before applying. Use --reason CODE or --reason-map JSON.")
                return 2
            try:
                result = cr.apply_count_reconciliation(rec, bdir, spoilage_path=spoilage_path,
                                                       store=store, mapping=mapping)
                print(f"Applied counts: {result['updated']} inventory row(s), "
                      f"{result['spoilage_reconciled']} spoilage lot set(s) reconciled, "
                      f"backup {result['backup_dir']}"
                      + (f" (spoilage: {result['spoilage_error']})" if result.get("spoilage_error") else ""))
            except ValueError as exc:
                print(f"ERROR: {exc}")
                return 2
        if args.json:
            _print_json({"staged": staged, "reconciliation": rec,
                         **({"applied": result} if result is not None else {})})
        return 0
    finally:
        store.close()


def cmd_export_counts(args) -> int:
    catalog = tr.load_local_catalog(_barcode_dir(args))
    try:
        scope = tr.resolve_database_scope(catalog, getattr(args, "db_scope", None))
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    built = cr.build_count_export(catalog, db_slugs=scope, month=getattr(args, "month", None))
    out = getattr(args, "out", None) or "."
    out_path = out if str(out).lower().endswith(".txt") else os.path.join(out, built["filename"])
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(built["text"])
    print(f"Wrote {out_path}: {built['summary']['rows']} item(s), "
          f"{built['summary']['units']} unit(s), month {built['month']}")
    if getattr(args, "json", False):
        _print_json({"file": os.path.abspath(out_path), **built["summary"],
                     "month": built["month"], "filename": built["filename"]})
    return 0


def cmd_price_sync(args) -> int:
    store = _store(args)
    try:
        bdir = _barcode_dir(args)
        catalog = tr.load_local_catalog(bdir)
        mapping = tr.MappingConfig(getattr(args, "mapping", None) or tr.default_mapping_path())
        result = ps.build_price_sync(catalog, _copos_db(args),
                                     today=getattr(args, "today", None),
                                     tolerance=float(getattr(args, "tolerance", 0.005) or 0.005),
                                     limit=int(getattr(args, "limit", 250) or 250), mapping=mapping)
        if not args.json:
            print(ps.price_sync_text(result, max_rows=min(int(getattr(args, "limit", 40) or 40), 100)))
        export = None
        if getattr(args, "out", None):
            export = ps.price_push_text(result, direction=getattr(args, "direction", "local_to_copos"))
            out_dir = args.out
            os.makedirs(out_dir, exist_ok=True)
            out_path = os.path.join(out_dir, export["filename"])
            with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(export["text"])
            print(f"Wrote {out_path}: {export['summary']['rows']} pricing row(s) "
                  f"({export['direction']})")
            export["file"] = os.path.abspath(out_path)
        applied = None
        if args.apply:
            fields = tuple(x.strip() for x in str(getattr(args, "fields", "srp,cost")).split(",") if x.strip())
            applied = ps.apply_price_sync_to_inventory(
                result, bdir, direction="copos_to_inventory", fields=fields, store=store, mapping=mapping)
            print(f"Applied price sync: {applied['updated']} inventory row(s) updated "
                  f"({', '.join(applied['fields'])}), backup {applied.get('backup_dir') or '—'}")
        if args.json:
            _print_json({"price_sync": result, "export": export, "applied": applied})
        return 0
    except (ValueError, FileNotFoundError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}")
        return 2
    finally:
        store.close()


def cmd_registry(args) -> int:
    mapping = tr.MappingConfig(getattr(args, "mapping", None) or tr.default_mapping_path())
    action = getattr(args, "action", "show") or "show"
    if action == "show":
        snap = mr.registry_snapshot(mapping)
        if getattr(args, "json", False):
            _print_json(snap)
        else:
            print(mr.registry_text(snap))
        return 0
    if action == "export":
        snap = mr.registry_snapshot(mapping)
        out = getattr(args, "file", None) or "mapping-registry.json"
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, indent=2)
            fh.write("\n")
        print(f"Wrote registry snapshot {out} ({len(snap['categories'])} categories, "
              f"{len(snap['locations'])} locations, {len(snap['plu_aliases'])} aliases, "
              f"{len(snap['field_provenance'])} provenance)")
        return 0
    if action == "import":
        path = getattr(args, "file", None)
        if not path:
            print("ERROR: --file is required for registry import")
            return 2
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        counts = mr.import_registry(mapping, data, mode="replace" if getattr(args, "replace", False) else "merge", save=True)
        print(f"Imported registry {path}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
        return 0
    if action == "category":
        name = getattr(args, "name", None)
        if not name:
            print("ERROR: --name is required")
            return 2
        entry = {}
        for attr, key in (("code", "code"), ("description", "description"), ("department", "department"),
                          ("food", "food"), ("random_weight", "random_weight"), ("margin", "margin")):
            val = getattr(args, attr, None)
            if val is not None:
                entry[key] = val
        active = False if getattr(args, "delete", False) else (getattr(args, "active", True) if getattr(args, "active", True) is not None else True)
        cur = mr.set_category(mapping, name, entry, active=active, save=True)
        print(("Deleted/inactivated" if not cur["active"] else "Saved") + f" category mapping {name}: {cur}")
        return 0
    if action == "location":
        slug = getattr(args, "slug", None) or getattr(args, "name", None)
        if not slug:
            print("ERROR: --slug is required")
            return 2
        entry = {}
        for attr, key in (("label", "db_label"), ("copos_department", "copos_department"),
                          ("copos_location", "copos_location"), ("note", "note")):
            val = getattr(args, attr, None)
            if val is not None:
                entry[key] = val
        active = False if getattr(args, "delete", False) else True
        cur = mr.set_location(mapping, slug, entry, active=active, save=True)
        print(("Deleted/inactivated" if not cur["active"] else "Saved") + f" location mapping {slug}: {cur}")
        return 0
    if action == "alias":
        canonical = getattr(args, "canonical", None)
        alias = getattr(args, "alias", None)
        if not canonical or not alias:
            print("ERROR: --canonical and --alias are required")
            return 2
        if getattr(args, "delete", False):
            removed = mr.remove_alias(mapping, canonical, alias, save=True)
            print(f"Removed {removed} alias mapping(s)")
            return 0
        entry = mr.add_alias(mapping, canonical, alias,
                             alias_kind=getattr(args, "alias_kind", None) or "plu",
                             label=getattr(args, "label", None) or "",
                             note=getattr(args, "note", None) or "", active=True, save=True)
        print(f"Saved alias mapping: {entry}")
        return 0
    if action == "provenance":
        required = ("entity_key", "field", "source")
        if any(not getattr(args, a, None) for a in required):
            print("ERROR: --entity-key, --field and --source are required")
            return 2
        entry = mr.record_provenance(
            mapping, getattr(args, "entity_type", None) or "product",
            args.entity_key, args.field, getattr(args, "value", None) or "",
            args.source, getattr(args, "source_ref", None) or "",
            float(getattr(args, "confidence", 1.0) or 1.0), save=True)
        print(f"Saved provenance: {entry}")
        return 0
    if action == "settings":
        key = getattr(args, "key", None)
        if not key:
            print("ERROR: --key is required")
            return 2
        if getattr(args, "delete", False):
            mapping.data.pop(key, None)
        else:
            mapping.data[key] = getattr(args, "value", "")
        mapping.save()
        print(f"Updated registry setting {key}")
        return 0
    print("ERROR: unknown registry action: " + str(action))
    return 2


def cmd_data_quality(args) -> int:
    bdir = _barcode_dir(args)
    catalog = tr.load_local_catalog(bdir)
    mapping = tr.MappingConfig(getattr(args, "mapping", None) or tr.default_mapping_path())
    result = dq.build_from_sources(
        catalog, _copos_db(args), _spoilage_db(args),
        today=getattr(args, "today", None) or getattr(args, "date", None),
        limit=int(getattr(args, "limit", 500) or 500), mapping=mapping)
    if getattr(args, "out", None):
        exported = dq.export_findings_json(result, args.out)
        print(f"Wrote work inbox JSON {exported['file']} ({exported['findings']} finding(s))")
    if getattr(args, "csv", None):
        exported = dq.export_findings_csv(result, args.csv)
        print(f"Wrote work inbox CSV {exported['file']} ({exported['findings']} finding(s))")
    if getattr(args, "json", False):
        _print_json(result)
    elif not getattr(args, "out", None) and not getattr(args, "csv", None):
        print(dq.data_quality_text(result, max_rows=int(getattr(args, "rows", 40) or 40)))
    return 0


def cmd_ops_ledger(args) -> int:
    store = _store(args)
    try:
        result = ol.build_local_ledger(store, limit=int(getattr(args, "limit", 500) or 500),
                                       category=getattr(args, "category", "") or "",
                                       search=getattr(args, "search", "") or "")
    finally:
        store.close()
    if getattr(args, "out", None):
        exported = ol.export_ledger_json(result, args.out)
        print(f"Wrote ops ledger JSON {exported['file']} ({exported['entries']} event(s))")
    if getattr(args, "csv", None):
        exported = ol.export_ledger_csv(result, args.csv)
        print(f"Wrote ops ledger CSV {exported['file']} ({exported['entries']} event(s))")
    if getattr(args, "json", False):
        _print_json(result)
    elif not getattr(args, "out", None) and not getattr(args, "csv", None):
        print(ol.ops_ledger_text(result, max_rows=int(getattr(args, "rows", 50) or 50)))
    return 0


def cmd_scenario(args) -> int:
    bdir = _barcode_dir(args)
    catalog = tr.load_local_catalog(bdir)
    mapping = tr.MappingConfig(getattr(args, "mapping", None) or tr.default_mapping_path())
    params = sl.normalize_params({
        "horizon_days": getattr(args, "horizon_days", 14),
        "demand_change_pct": getattr(args, "demand_pct", 0),
        "price_change_pct": getattr(args, "price_pct", 0),
        "cost_change_pct": getattr(args, "cost_pct", 0),
        "shrink_change_pct": getattr(args, "shrink_pct", 0),
        "category": getattr(args, "category", "") or "",
        "db_slugs": getattr(args, "db_scope", None) or [],
    })
    projection = sl.build_from_sources(
        catalog, _copos_db(args), _spoilage_db(args), params=params,
        today=getattr(args, "today", None), limit=int(getattr(args, "limit", 150) or 150),
        mapping=mapping)
    if getattr(args, "out", None):
        exported = sl.export_projection_json(projection, args.out, meta={"params": params})
        print(f"Wrote scenario projection JSON {exported['file']} ({exported['rows']} row(s))")
    if getattr(args, "csv", None):
        exported = sl.export_rows_csv(projection, args.csv)
        print(f"Wrote scenario rows CSV {exported['file']} ({exported['rows']} row(s))")
    if getattr(args, "json", False):
        _print_json(projection)
    elif not getattr(args, "out", None) and not getattr(args, "csv", None):
        print(sl.scenario_text(projection, max_rows=int(getattr(args, "rows", 15) or 15)))
    return 0


def cmd_replenish(args) -> int:
    bdir = _barcode_dir(args)
    catalog = tr.load_local_catalog(bdir)
    mapping = tr.MappingConfig(getattr(args, "mapping", None) or tr.default_mapping_path())
    store_path = getattr(args, "store", None) or tr.default_store_path()
    store = BridgeStore(store_path) if (getattr(args, "store", None) or os.path.isfile(store_path)) else None
    try:
        today = getattr(args, "today", None)
        recent_sales = {}
        if store is not None:
            try:
                today_iso = rp._today(today).isoformat()
                recent_sales = sbr.recent_sales_from_store(store, today_iso)
            except Exception:
                recent_sales = {}
        params = rp.normalize_params({
            "lead_days": getattr(args, "lead_days", 3), "safety_days": getattr(args, "safety_days", 3),
            "par_days": getattr(args, "par_days", 10), "fallback_par_units": getattr(args, "fallback_par", 6),
            "fallback_reorder_floor": getattr(args, "fallback_floor", 2),
            "category": getattr(args, "category", "") or "", "vendor": getattr(args, "vendor", "") or "",
            "db_slugs": getattr(args, "db_scope", None) or [],
        })
        result = rp.build_from_sources(
            catalog, _copos_db(args), _spoilage_db(args), params=params, today=today,
            limit=int(getattr(args, "limit", 300) or 300), mapping=mapping,
            recent_sales=recent_sales)
    finally:
        if store is not None:
            store.close()
    if getattr(args, "out", None):
        exported = rp.export_replenishment_json(result, args.out)
        print(f"Wrote replenishment JSON {exported['file']} ({exported['rows']} row(s))")
    if getattr(args, "csv", None):
        exported = rp.export_replenishment_csv(result, args.csv)
        print(f"Wrote replenishment CSV {exported['file']} ({exported['rows']} row(s))")
    if getattr(args, "json", False):
        _print_json(result)
    elif not getattr(args, "out", None) and not getattr(args, "csv", None):
        print(rp.replenishment_text(result, max_rows=int(getattr(args, "rows", 30) or 30)))
    return 0


def cmd_analytics(args) -> int:
    bdir = _barcode_dir(args)
    catalog = tr.load_local_catalog(bdir)
    mapping = tr.MappingConfig(getattr(args, "mapping", None) or tr.default_mapping_path())
    store_path = getattr(args, "store", None) or tr.default_store_path()
    store = BridgeStore(store_path) if (getattr(args, "store", None) or os.path.isfile(store_path)) else None
    try:
        limit = int(getattr(args, "limit", 200) or 200)
        params = an.normalize_params({
            "days": getattr(args, "days", 30),
            "category": getattr(args, "category", "") or "",
            "vendor": getattr(args, "vendor", "") or "",
            "db_slugs": getattr(args, "db_scope", None) or [],
            "limit": limit,
        })
        result = an.build_from_sources(
            catalog, _copos_db(args), _spoilage_db(args), store=store,
            params=params, today=getattr(args, "today", None), limit=limit,
            mapping=mapping, health=True)
    finally:
        if store is not None:
            store.close()
    if getattr(args, "out", None):
        exported = an.export_analytics_json(result, args.out)
        print(f"Wrote analytics JSON {exported['file']} ({exported['rows']} row(s))")
    if getattr(args, "csv", None):
        exported = an.export_daily_csv(result, args.csv)
        print(f"Wrote analytics daily CSV {exported['file']} ({exported['rows']} row(s))")
    if getattr(args, "csv_top", None):
        exported = an.export_top_csv(result, args.csv_top)
        print(f"Wrote analytics top sellers CSV {exported['file']} ({exported['rows']} row(s))")
    if getattr(args, "json", False):
        _print_json(result)
    elif not getattr(args, "out", None) and not getattr(args, "csv", None) and not getattr(args, "csv_top", None):
        print(an.analytics_text(result, max_rows=int(getattr(args, "rows", 30) or 30)))
    return 0


def cmd_daily_movement(args) -> int:
    """Show staged daily movement numbers (report totals + rows)."""
    store = _store(args)
    try:
        reports = store.daily_movement_reports()
        date = getattr(args, "date", None)
        if date:
            reports = [r for r in reports if r.get("period_end") == date]
        if not reports:
            print("No daily movement report staged.")
            if args.json:
                _print_json({"reports": [], "rows": []})
            return 0
        out = []
        for rep in reports:
            payload = store.daily_movement_report(rep["period_end"])
            if not payload:
                continue
            rows = payload["rows"]
            if getattr(args, "upc", None):
                rows = [r for r in rows if r["item_code"] == args.upc]
            out.append({
                "period_start": payload["period_start"],
                "period_end": payload["period_end"],
                "metadata": payload["metadata"],
                "totals": payload["totals"],
                "rows": rows,
            })
            meta = payload["metadata"]
            totals = payload["totals"]
            print(f"Daily movement {payload['period_start']} → {payload['period_end']} "
                  f"({len(rows)} row(s)) · "
                  f"Qty Sold {totals.get('qty_sold', 0) or 0:g} · "
                  f"Qty Spoiled {sum(float(r.get('qty_spoiled') or 0) for r in rows):g} · "
                  f"$Sold {totals.get('total_srp', 0) or 0:g}")
            if args.verbose:
                print(f"  Report created {meta.get('created_on', '')}; filters: "
                      f"{meta.get('vendor_filter', '')} / {meta.get('brand_filter', '')} / "
                      f"{meta.get('category_filter', '')} / {meta.get('departments', '')}")
                for r in rows[:80]:
                    print(f"  {r['item_code']:<16} {str(r.get('description') or '')[:36]:<36} "
                          f"sold {float(r.get('qty_sold') or 0):g} "
                          f"spoiled {float(r.get('qty_spoiled') or 0):g}")
        if args.json:
            _print_json({"reports": out})
        return 0
    finally:
        store.close()


def cmd_status(args) -> int:
    bdir = _barcode_dir(args)
    print(f"Database          : {os.path.abspath(bdir)}")
    try:
        cat = tr.load_local_catalog(bdir)
        labels = ", ".join(f"{d['label']} ({d['count']})" for d in cat["databases"])
        print(f"Local catalog     : {len(cat['rows'])} products in {len(cat['databases'])} databases ({cat.get('backend', '')})")
        print(f"                    {labels}")
        print(f"Local categories  : {len(cat['categories'])}")
    except FileNotFoundError as exc:
        print(f"Local catalog     : {exc}")
    store = _store(args)
    try:
        items = store.items()
        cats = store.categories()
        summary = store.sales_summary()
        print(f"Staging store     : {store.path}")
        print(f"  CoPOS items     : {len(items)}")
        print(f"  CoPOS categories: {len(cats)}")
        print(f"  Sales / returns : {summary.get('sales_count', 0)} / {summary.get('return_count', 0)}"
              f" (net total {summary.get('sales_total', 0) - summary.get('returns_total', 0):.2f})")
        print(f"  Movement rows   : {len(store.movement())}")
        print(f"  Daily movement  : {len(store.daily_movement_rows())} row(s) across "
              f"{len(store.daily_movement_reports())} report(s)")
        print(f"  Count rows      : {len(store.counts())}")
        print(f"  Links           : {len(store.links())}")
    finally:
        store.close()
    return 0


def cmd_export(args) -> int:
    bdir = _barcode_dir(args)
    mp = args.mapping or tr.default_mapping_path()
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), "copos-out")
    try:
        cat = tr.load_local_catalog(bdir)
        scope = tr.resolve_database_scope(cat, getattr(args, "db_scope", None))
        cat = tr.filter_catalog(cat, scope) if scope is not None else cat
        manifest = tr.export_files(bdir, mp, out, catalog=cat, prefix=args.prefix)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    s = manifest["summary"]
    print(f"Wrote CoPOS files to {os.path.abspath(out)}")
    for kind, path in manifest["files"].items():
        print(f"  {kind:10s} {os.path.basename(path)}")
    print(f"Items: {s['items']}  Categories: {s['categories']}  Pricing rows: {s['pricing_rows']}")
    print(f"Local rows: {s['local_rows']}  Duplicates merged: {s['duplicates_merged']}  "
          f"Warnings: {s['warnings']}  Notes: {s['notes']}")
    if args.verbose and (manifest["warnings"] or manifest["notes"]):
        for w in (manifest["warnings"] + manifest["notes"])[:80]:
            print(f"  [{w['level']}] {w['code']}: {w['message']}")
    if args.json:
        _print_json(manifest)
    return 0


def cmd_classify(args) -> int:
    for path in args.files:
        print(f"{os.path.basename(path)}\t{fmt.detect_kind(path)}")
    return 0


def cmd_fields(args) -> int:
    print("Importable fields (field key -> local column(s) <- CoPOS headings):")
    for line in tr.import_field_help_lines():
        print("  " + line)
    print('\nUse with: import-items FILE... --fields "Unit SRP" [--overwrite] [--apply]')
    print('Field selection accepts field keys, aliases or CoPOS column headings,')
    print('comma-separated and/or repeated (--fields "price,title" --fields "Unit SRP").')
    print('"all" (or omitting --fields) imports every field. Matching always uses')
    print('UPC/alt codes; only the selected fields are filled/compared/applied.')
    return 0


def cmd_import_items(args) -> int:
    bdir = _barcode_dir(args)
    store = _store(args)
    mapping = tr.MappingConfig(args.mapping or tr.default_mapping_path())
    try:
        try:
            selected_fields = tr.resolve_field_selection(args.fields)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        if args.fields is not None:
            print(f"Fields: {tr.field_selection_label(selected_fields)}")
        for path in args.files:
            low = path.lower()
            kind = "items" if low.endswith((".xlsx", ".xlsm")) else fmt.detect_kind(path)
            print(f"Importing {os.path.basename(path)} (detected: {kind})")
            if kind == "items" and low.endswith((".xlsx", ".xlsm")):
                items, meta = tr.parse_copos_items_xlsx_file(path)
                res = store.upsert_items(items, source_file=os.path.basename(path))
                res["parsed"] = len(items)
                print(f"  XLSX parsed={len(items)} sheet={meta.get('sheet', '')}")
            elif kind == "categories":
                res = tr.import_categories_file(path, store)
            elif kind == "pricing":
                res = tr.import_pricing_file(path, store)
            elif kind == "sale_file":
                res = tr.import_sale_file(path, store)
            elif kind == "movement":
                res = tr.import_movement_file(path, store)
            elif kind == "counts":
                res = tr.import_counts_file(path, store)
            elif kind == "tlog":
                res = tr.import_tlog_file(path, store)
            else:
                res = tr.import_items_file(path, store)
            print("  " + ", ".join(f"{k}={v}" for k, v in res.items()
                                   if k in ("parsed", "added", "updated", "rows", "headers", "lines")))
            if kind == "movement" and res.get("top_products"):
                print("  Top 10 products by 6-month units sold:")
                for item in res["top_products"]:
                    print(f"   {item['rank']:>2}. {item['code']:<16} "
                          f"{str(item.get('description') or '')[:44]:<44} "
                          f"6mo {item.get('sold_6mo', 0):g}, 3mo {item.get('sold_3mo', 0):g}, "
                          f"30d {item.get('sold_30d', 0):g}")
        # Always build a plan from the staging store's current items so that
        # category/pricing/movement-only imports still preview correctly.
        staged = [dict(r) for r in store.items()]
        # convert store rows to plan input shape
        plan_input = [_store_row_to_item(r) for r in staged]
        cat = tr.load_local_catalog(bdir)
        try:
            scope = tr.resolve_database_scope(cat, args.db_scope)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        if scope is not None:
            print(f"Database scope: {', '.join(scope)}")
        cats_by_code = {c["code"]: dict(c) for c in store.categories()}
        plan = tr.build_import_plan(plan_input, cat, mapping, cats_by_code,
                                    fields=selected_fields, db_slugs=scope)
        target_label = args.target_label
        if scope is not None:
            scope_dbs = [d for d in cat["databases"]
                         if (d.get("slug") or "") in set(scope)]
            scope_labels = {(d.get("label") or "") for d in scope_dbs}
            scope_slugs = {d.get("slug") or "" for d in scope_dbs}
            if target_label:
                existing_target = next(
                    (d for d in cat["databases"]
                     if target_label in (d.get("label"), d.get("slug"))), None)
                if existing_target and existing_target.get("slug") not in set(scope):
                    print(f"ERROR: target database {target_label!r} is outside --db-scope")
                    return 2
            elif plan.get("entries") and any(e["status"] == "new" for e in plan["entries"]):
                if scope_labels:
                    target_label = scope_dbs[0].get("label")
                    print(f"Defaulting target database to selected database: {target_label}")
        c = plan["counts"]
        print(f"Plan: {c['matched']} matched, {c['new']} new, "
              f"{c['conflicts']} field conflicts, {c['duplicate_copos']} CoPOS duplicates")
        if args.verbose or not args.apply:
            for e in plan["entries"]:
                local = e.get("local") or {}
                label = e["status"]
                extra = ""
                if e["status"] == "matched":
                    extra = f" [{local.get('db', '')} {local.get('upc', '')}]"
                    if e["fill"]:
                        extra += " fill=" + ",".join(sorted(e["fill"].keys()))
                    if e["conflicts"]:
                        extra += " conflicts=" + ",".join(
                            f"{x['field']}({x['ours']}!={x['copos']})" for x in e["conflicts"])
                print(f"  {e['item_code']:<16} {label:<9} {e['copos'].get('description', '')[:40]}{extra}")
        if args.json:
            _print_json(plan)
        if args.apply:
            res = tr.apply_import_plan(
                plan, bdir, target_label=target_label, mapping=mapping,
                overwrite=args.overwrite, overwrite_qty=args.overwrite_qty,
                apply_new=not args.no_new, store=store)
            print(f"Applied: {res['added']} added, {res['updated']} updated, "
                  f"{res['skipped']} skipped, {res['conflicts']} conflicts, "
                  f"{res['duplicates_copos']} CoPOS duplicates")
            print(f"Fields applied: {tr.field_selection_label(res.get('fields'))}")
            print(f"Backup: {res['backup_dir']}")
            print(f"Target database: {res['target_db']}")
            if args.json:
                _print_json(res)
        mapping.save()
    finally:
        store.close()
    return 0


def _store_row_to_item(row) -> dict:
    d = dict(row)
    for k in ("raw_json",):
        d.setdefault(k, "")
    if d.get("raw_json"):
        try:
            d["raw"] = json.loads(d["raw_json"])
        except ValueError:
            pass
    # ensure numeric/bool fields sensible
    return d


def cmd_import_file(args) -> int:
    """Import arbitrary non-item CoPOS files into the staging store."""
    store = _store(args)
    try:
        for path in args.files:
            kind = args.kind or fmt.detect_kind(path)
            print(f"{os.path.basename(path)} -> {kind}")
            if kind == "tlog":
                res = tr.import_tlog_file(path, store)
                s = res["summary"]
                print(f"  transactions={res['parsed_transactions']} headers={res['headers']} lines={res['lines']}")
                print(f"  sales={s['sales_count']} returns={s['return_count']} "
                      f"net={s['sales_total'] - s['returns_total']:.2f} tax={s['sales_tax']:.2f}")
                for t in s["top_items"][:5]:
                    print(f"    top {t['item_code'] or t['canonical_key']}: qty={t['net_qty']} sales={t['net_sales']}")
                if s["unmatched_codes"]:
                    print(f"    unmatched codes: {len(s['unmatched_codes'])}")
            elif kind == "counts":
                res = tr.import_counts_file(path, store)
                print(f"  rows={res['rows']} month={res['count_month'] or '(none)'}")
            else:
                res = tr.import_any_file(path, kind, store)
            if res.get("error"):
                print(f"  ERROR: {res['error']}")
            elif args.json:
                _print_json(res)
            if kind in ("movement", "daily_movement") and res.get("top_products"):
                label = ("Top 10 products by Qty Sold" if kind == "daily_movement"
                         else "Top 10 products by 6-month units sold")
                print(f"  {label}:")
                for item in res["top_products"]:
                    print(f"   {item.get('rank', ''):>2}. {item.get('code', ''):<16} "
                          f"{str(item.get('description') or '')[:44]:<44} "
                          f"units {float(item.get('units', item.get('qty_sold', item.get('sold_6mo', 0))) or 0):g}")
    finally:
        store.close()
    return 0


def cmd_counts(args) -> int:
    bdir = _barcode_dir(args)
    store = _store(args)
    try:
        cat = tr.load_local_catalog(bdir)
        try:
            scope = tr.resolve_database_scope(cat, getattr(args, "db_scope", None))
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        pricing = tr.MappingConfig(args.mapping or tr.default_mapping_path())
        comp = tr.compare_counts(store, cat, pricing, count_month=args.month, db_slugs=scope)
        t = comp["totals"]
        print(f"Count month: {comp['count_month'] or '(none)'}  matched={t['matched']} "
              f"unknown={t['unknown']} variances={t['variance_rows']}  "
              f"local units={t['local_qty']:.0f} CoPOS units={t['copos_qty']:.0f}")
        for e in comp["entries"]:
            if e["status"] == "unknown":
                print(f"  {e['item_code']:<16} UNKNOWN CoPOS qty={e['copos_qty']:g} {e['description'][:40]}")
            elif e["status"] == "variance":
                print(f"  {e['item_code']:<16} {e['local']['db']:<20} local={e['local_qty']:g} "
                      f"copos={e['copos_qty']:g} delta={e['delta']:+g} {e['description'][:30]}")
        if args.json:
            _print_json(comp)
        if args.apply:
            res = tr.apply_counts(comp, bdir, store)
            print(f"Applied quantities: {res['updated']} rows updated; backup {res['backup_dir']}")
    finally:
        store.close()
    return 0


def cmd_backups(args) -> int:
    bdir = _barcode_dir(args)
    ledger = bk.BackupLedger(bdir)
    action = getattr(args, "backup_action", None) or "list"
    try:
        if action == "list":
            records = ledger.records(include_pruned=bool(getattr(args, "all", False)))
            if getattr(args, "json", False):
                _print_json(records)
                return 0
            print(f"Backups root: {ledger.root}")
            if not records:
                print("No CoPOS import backups recorded yet.")
                return 0
            for rec in records:
                print(ledger.format_row(rec))
                for f in rec.get("files") or []:
                    state = "existed" if f.get("existed") else "created by import"
                    print(f"    {f.get('name')}  [{state}]  {f.get('original')}")
            return 0
        if action == "restore":
            if not getattr(args, "backup_id", None):
                print("ERROR: backups restore requires a backup id (see `backups list`).")
                return 2
            res = ledger.restore(args.backup_id)
            print(f"Restored backup {res['restore_of']}")
            for p in res.get("restored", []):
                print(f"  restored {p}")
            for p in res.get("removed", []):
                print(f"  removed  {p} (created by import)")
            print(f"Safety snapshot saved: {res.get('safety_backup_id')} ({res.get('safety_backup_dir')})")
            if getattr(args, "json", False):
                _print_json(res)
            return 0
        if action == "delete":
            if not getattr(args, "backup_id", None):
                print("ERROR: backups delete requires a backup id.")
                return 2
            res = ledger.delete(args.backup_id)
            print(f"Deleted backup {res['id']} ({res.get('deleted_backup_dir', '')})")
            return 0
        if action == "prune":
            pruned = ledger.prune(keep=getattr(args, "keep", bk.KEEP_DEFAULT) or bk.KEEP_DEFAULT)
            print(f"Pruned {len(pruned)} old backup(s); kept {args.keep} newest per target")
            for bid in pruned:
                print(f"  pruned {bid}")
            return 0
        print(f"ERROR: unknown backups action {action!r}")
        return 2
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}")
        return 2


def cmd_report(args) -> int:
    store = _store(args)
    try:
        s = store.sales_summary()
        print(f"Sales: {s['sales_count']}  Returns: {s['return_count']}  "
              f"Net: {s['sales_total'] - s['returns_total']:.2f}  Tax: {s['sales_tax']:.2f}  "
              f"Gross profit: {s['gross_profit']:.2f}")
        print("Top items (net qty):")
        for t in s["top_items"]:
            print(f"  {t['item_code'] or t['canonical_key']:<16} qty={t['net_qty']:g} "
                  f"sales={t['net_sales']:.2f}")
        if s["unmatched_codes"]:
            print(f"Unmatched codes: {', '.join(s['unmatched_codes'][:20])}")
        if args.json:
            _print_json(s)
    finally:
        store.close()
    return 0


def cmd_mapping(args) -> int:
    bdir = _barcode_dir(args)
    mp = args.mapping or tr.default_mapping_path()
    mapping = tr.MappingConfig(mp)
    cat = tr.load_local_catalog(bdir)
    added = mapping.ensure_categories(cat["categories"])
    if added:
        print(f"Added {len(added)} auto category mappings:")
        for name in added:
            e = mapping.category(name)
            print(f"  {name:<28} -> {e['code']:<8} dept={e['department']} rw={e['random_weight']}")
    if not args.dry_run:
        mapping.save()
        print(f"Saved mapping: {mapping.path}")
    print(f"Categories mapped: {len(mapping.data['categories'])}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="copos-bridge", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--store", help="staging SQLite store path (default ./copos-bridge.db)")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--barcode-dir", "--database", dest="barcode_dir",
                        help="SQLite database path (CoPOS sim items DB, barcode-inventory DB) or barcode-inventory databases/ folder (default: built ../copos-sim/copos-sim.db when present)")
        sp.add_argument("--mapping", help="mapping JSON path (default ./copos-mapping.json)")
        sp.add_argument("--json", action="store_true", help="also print machine-readable JSON")
        sp.add_argument("--verbose", action="store_true")

    sp = sub.add_parser("status", help="show local catalog and staging store status")
    common(sp)
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("export", help="build CoPOS ITMCAT/ITEMS/IPTMP files from local databases")
    common(sp)
    sp.add_argument("--out", help="output directory (default ./copos-out)")
    sp.add_argument("--prefix", default="001", help="### suffix for ITEMS###.TXT / IPTMP###.TXT")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]",
                    help="only export these inventory database labels or slugs (default all)")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("classify", help="detect the CoPOS layout of one or more files")
    common(sp)
    sp.add_argument("files", nargs="+")
    sp.set_defaults(func=cmd_classify)

    sp = sub.add_parser(
        "import-items",
        help="import CoPOS item/template files and preview or apply the merge",
        epilog=("Available fields / CoPOS headings:\n  "
                + "\n  ".join(tr.import_field_help_lines())
                + '\n\nExamples:\n'
                  '  # only fill/compare prices using the CoPOS "Unit SRP" heading\n'
                  '  copos_bridge_cli.py import-items ITEMS001.TXT --fields "Unit SRP"\n'
                  '  # apply prices only, overwriting existing prices, no new items\n'
                  '  copos_bridge_cli.py import-items ITEMS001.TXT --fields price --overwrite --no-new --apply\n'
                  '  # headings can be comma-separated or repeated\n'
                  '  copos_bridge_cli.py import-items ITEMS001.TXT --headings "Description,Unit SRP"\n'),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    common(sp)
    sp.add_argument("files", nargs="+")
    sp.add_argument("--fields", "--headings", "--only", dest="fields", action="append",
                    metavar="FIELD[,FIELD...]",
                    help="only import these fields/CoPOS headings (comma-separated or repeated; "
                         "'all' = everything, default)")
    sp.add_argument("--apply", action="store_true", help="write changes to local databases (backed up)")
    sp.add_argument("--target-label", default=None, help="database label for new items (default copos-import)")
    sp.add_argument("--overwrite", action="store_true", help="replace differing existing fields")
    sp.add_argument("--overwrite-qty", action="store_true", help="also apply CoPOS on-hand quantities")
    sp.add_argument("--no-new", action="store_true", help="do not create new items")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]",
                    help="only match/update these inventory database labels or slugs (default all; comma/repeat)")
    sp.set_defaults(func=cmd_import_items)

    sp = sub.add_parser("fields", help="list importable fields and CoPOS column headings")
    sp.set_defaults(func=cmd_fields)

    sp = sub.add_parser("import-daily-movement",
                        help="import CoPOS 3.21 daily sales/spoilage report; apply sales + spoilage to inventory")
    common(sp)
    sp.add_argument("files", nargs="+")
    sp.add_argument("--apply", action="store_true",
                    help="write changes: subtract Qty Sold + Qty Spoiled from inventory and mark spoilage thrown away")
    sp.add_argument("--spoilage-db", help="local Spoilage Tracker SQLite path (default SPOILAGE_STORE or ../spoilage-tracker/spoilage.db)")
    sp.add_argument("--date", help="report period end date YYYY-MM-DD when several reports are staged")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]",
                    help="only match/update these inventory database labels or slugs (default all)")
    sp.add_argument("--no-default-new", action="store_true",
                    help="do not auto-add unmatched UPCs to the Default database (default: add them)")
    sp.set_defaults(func=cmd_import_daily_movement)

    sp = sub.add_parser("daily-close",
                        help="Daily Close: pull CoPOS simulator sales (or 3.21 files) -> preview/apply + spoil reconciliation")
    common(sp)
    sp.add_argument("files", nargs="*", help="optional CoPOS 3.21 report files (implies --source file)")
    sp.add_argument("--source", choices=["copos-db", "file"], default="copos-db",
                    help="source: built CoPOS simulator DB (default) or Option 3.21 files")
    sp.add_argument("--copos-db", help="local CoPOS simulator SQLite DB (default COPOS_SIM_DB/COPOS_DB_PATH or sibling ../copos-sim/copos-sim.db)")
    sp.add_argument("--from", dest="from_date", help="From Date YYYY-MM-DD (default yesterday)")
    sp.add_argument("--to", dest="to_date", help="Thru Date YYYY-MM-DD")
    sp.add_argument("--date", help="single report date YYYY-MM-DD")
    sp.add_argument("--spoilage-db", help="Spoilage Tracker SQLite path (default SPOILAGE_STORE or sibling)")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]",
                    help="only match/update these inventory database labels or slugs (default all)")
    sp.add_argument("--no-default-new", action="store_true",
                    help="do not auto-add unmatched UPCs to the Default database")
    sp.add_argument("--apply", action="store_true",
                    help="write changes to inventory/spoilage (backed up; idempotent per period)")
    sp.set_defaults(func=cmd_daily_close)

    sp = sub.add_parser("sell-by",
                        help="sell-by risk / replenishment report (CoPOS velocity + inventory + spoilage)")
    common(sp)
    sp.add_argument("--copos-db", help="local CoPOS simulator SQLite DB")
    sp.add_argument("--spoilage-db", help="Spoilage Tracker SQLite path")
    sp.add_argument("--days", type=int, default=14, help="expiry risk window in days (default 14)")
    sp.add_argument("--limit", type=int, default=100, help="max rows to output (default 100)")
    sp.add_argument("--today", help="override today YYYY-MM-DD (for tests/reproducibility)")
    sp.set_defaults(func=cmd_sell_by)

    sp = sub.add_parser("count-reconcile",
                        help="reconcile CoPOS counts (simulator DB or INYYYYMM files) with inventory + spoilage lots, reasons, apply")
    common(sp)
    sp.add_argument("files", nargs="*", help="CoPOS INYYYYMM.TXT count files (otherwise pull simulator counts table)")
    sp.add_argument("--month", help="count month YYYYMM (default latest simulator/file month)")
    sp.add_argument("--copos-db", help="CoPOS simulator SQLite DB for counts source")
    sp.add_argument("--spoilage-db", help="Spoilage Tracker SQLite path")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]",
                    help="only compare these inventory database labels or slugs (default all)")
    sp.add_argument("--staged", action="store_true", help="use counts already staged in the bridge store")
    sp.add_argument("--reason", help="variance reason applied to all variance rows (before --apply)")
    sp.add_argument("--reason-map", help="JSON mapping item_code/upc -> reason code")
    sp.add_argument("--apply", action="store_true", help="apply reconciled counts + spoilage lot parity (backs up first)")
    sp.set_defaults(func=cmd_count_reconcile)

    sp = sub.add_parser("export-counts",
                        help="export local inventory counts as CoPOS INYYYYMM.TXT")
    common(sp)
    sp.add_argument("--month", help="count month YYYYMM (default current)")
    sp.add_argument("--out", help="output directory or .txt path (default ./INYYYYMM.TXT)")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]",
                    help="only export these inventory database labels or slugs (default all)")
    sp.set_defaults(func=cmd_export_counts)

    sp = sub.add_parser("price-sync",
                        help="price drift audit between inventory and CoPOS (+ export IPTMP / pull prices)")
    common(sp)
    sp.add_argument("--copos-db", help="local CoPOS simulator SQLite DB")
    sp.add_argument("--today", help="override today YYYY-MM-DD for sale-window checks")
    sp.add_argument("--tolerance", type=float, default=0.005, help="price difference tolerance (default 0.005)")
    sp.add_argument("--limit", type=int, default=250, help="max report rows (default 250)")
    sp.add_argument("--out", help="write CoPOS IPTMP001.TXT pricing file for mismatch rows here")
    sp.add_argument("--direction", choices=["local_to_copos", "copos_to_local"], default="local_to_copos",
                    help="pricing file direction (default local_to_copos)")
    sp.add_argument("--fields", default="srp,cost", help="inventory fields to pull with --apply (default srp,cost)")
    sp.add_argument("--apply", action="store_true",
                    help="pull CoPOS prices into local inventory (backed up; only difference rows)")
    sp.set_defaults(func=cmd_price_sync)

    sp = sub.add_parser("registry", help="show/edit shared local mapping registry (categories, locations, aliases, provenance)")
    common(sp)
    sp.add_argument("action", nargs="?", default="show",
                    choices=["show", "export", "import", "category", "location", "alias", "provenance", "settings"])
    sp.add_argument("--file", help="JSON file to import/export")
    sp.add_argument("--replace", action="store_true", help="replace active items on import")
    sp.add_argument("--name", help="category name (category action)")
    sp.add_argument("--code", help="CoPOS category code (<=8)")
    sp.add_argument("--description", help="CoPOS category description (<=30)")
    sp.add_argument("--department", help="CoPOS department")
    sp.add_argument("--food", help="Y/N food item")
    sp.add_argument("--random-weight", dest="random_weight", help="Y/N random weight")
    sp.add_argument("--margin", help="margin percent")
    sp.add_argument("--active", help="active 1/0")
    sp.add_argument("--delete", action="store_true", help="deactivate/remove target")
    sp.add_argument("--slug", help="location db_slug (location action)")
    sp.add_argument("--label", help="location/alias label")
    sp.add_argument("--copos-department", dest="copos_department", help="CoPOS department for location")
    sp.add_argument("--copos-location", dest="copos_location", help="CoPOS location for location")
    sp.add_argument("--note", help="note")
    sp.add_argument("--canonical", help="canonical key / UPC for alias/provenance")
    sp.add_argument("--alias", help="alias code")
    sp.add_argument("--alias-kind", dest="alias_kind", default="plu", help="alias kind (plu/alt_code/upc/gtin/vendor)")
    sp.add_argument("--entity-type", dest="entity_type", default="product", help="provenance entity type")
    sp.add_argument("--entity-key", dest="entity_key", help="provenance entity key / UPC")
    sp.add_argument("--field", help="provenance field name")
    sp.add_argument("--value", help="provenance field value")
    sp.add_argument("--source", help="provenance source system")
    sp.add_argument("--source-ref", dest="source_ref", help="provenance source reference")
    sp.add_argument("--confidence", type=float, default=1.0, help="provenance confidence 0..1")
    sp.add_argument("--key", help="settings key")
    sp.set_defaults(func=cmd_registry)

    sp = sub.add_parser("data-quality", help="data-quality work inbox findings (catalog audit, inventory quality, spoilage/expiry, registry gaps)")
    common(sp)
    sp.add_argument("--copos-db", help="CoPOS simulator SQLite DB")
    sp.add_argument("--spoilage-db", help="Spoilage Tracker SQLite path")
    sp.add_argument("--today", help="as-of date YYYY-MM-DD (default today)")
    sp.add_argument("--limit", type=int, default=500, help="max findings (default 500)")
    sp.add_argument("--rows", type=int, default=40, help="text rows to print")
    sp.add_argument("--out", help="write findings JSON to path/file")
    sp.add_argument("--csv", help="write findings CSV to path/file")
    sp.set_defaults(func=cmd_data_quality)

    sp = sub.add_parser("ops-ledger", help="desktop local ops ledger preview (bridge audit_log) text/JSON/CSV export; full cross-system ledger is in web /api/ops-ledger")
    common(sp)
    sp.add_argument("--limit", type=int, default=500, help="max audit events (default 500)")
    sp.add_argument("--category", help="filter by ledger category")
    sp.add_argument("--search", help="filter by detail/target/action text")
    sp.add_argument("--rows", type=int, default=50, help="text rows to print")
    sp.add_argument("--out", help="write ledger JSON to path/file")
    sp.add_argument("--csv", help="write ledger CSV to path/file")
    sp.set_defaults(func=cmd_ops_ledger)

    sp = sub.add_parser("scenario", help="Scenario Lab read-only what-if projection (stock + spoilage lots + CoPOS velocity/prices)")
    common(sp)
    sp.add_argument("--horizon-days", "--days", dest="horizon_days", type=int, default=14, help="horizon days 1..365 (default 14)")
    sp.add_argument("--demand-pct", dest="demand_pct", type=float, default=0, help="demand change percent (-90..500)")
    sp.add_argument("--price-pct", dest="price_pct", type=float, default=0, help="SRP change percent (-90..500)")
    sp.add_argument("--cost-pct", dest="cost_pct", type=float, default=0, help="cost change percent (-90..500)")
    sp.add_argument("--shrink-pct", dest="shrink_pct", type=float, default=0, help="shrink/spoilage change percent (-100..500)")
    sp.add_argument("--category", help="optional category filter")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]", help="optional aisle db_slug/label scope")
    sp.add_argument("--copos-db", help="CoPOS simulator SQLite DB")
    sp.add_argument("--spoilage-db", help="Spoilage Tracker SQLite path")
    sp.add_argument("--today", help="as-of date YYYY-MM-DD")
    sp.add_argument("--limit", type=int, default=150, help="max projection rows (default 150)")
    sp.add_argument("--rows", type=int, default=15, help="text rows to print")
    sp.add_argument("--out", help="write projection JSON")
    sp.add_argument("--csv", help="write projected rows CSV")
    sp.set_defaults(func=cmd_scenario)

    sp = sub.add_parser("replenish", help="read-only replenishment & par suggestions (inventory + spoilage + CoPOS sales/movement; inventory-only fallback)")
    common(sp)
    sp.add_argument("--lead-days", dest="lead_days", type=int, default=3, help="delivery lead time days (0..60)")
    sp.add_argument("--safety-days", dest="safety_days", type=int, default=3, help="safety stock days (0..60)")
    sp.add_argument("--par-days", dest="par_days", type=int, default=10, help="par cover days (>=1; default 10)")
    sp.add_argument("--fallback-par", dest="fallback_par", type=int, default=6, help="inventory-only fallback par units")
    sp.add_argument("--fallback-floor", dest="fallback_floor", type=int, default=2, help="inventory-only fallback reorder floor")
    sp.add_argument("--category", help="optional category filter")
    sp.add_argument("--vendor", help="optional vendor filter")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]", help="optional aisle db_slug/label scope")
    sp.add_argument("--copos-db", help="CoPOS simulator SQLite DB (sales velocity/prices)")
    sp.add_argument("--spoilage-db", help="Spoilage Tracker SQLite path")
    sp.add_argument("--today", help="as-of date YYYY-MM-DD")
    sp.add_argument("--limit", type=int, default=300, help="max rows (default 300)")
    sp.add_argument("--rows", type=int, default=30, help="text rows to print")
    sp.add_argument("--out", help="write suggestions JSON")
    sp.add_argument("--csv", help="write suggestion rows CSV")
    sp.set_defaults(func=cmd_replenish)

    sp = sub.add_parser("analytics", help="read-only analytics dashboard (analytics-v1; inventory snapshot + staged daily movement + spoilage lots + health insights)")
    common(sp)
    sp.add_argument("--days", type=int, default=30, help="current/previous period days 1..365 (default 30)")
    sp.add_argument("--category", help="optional category filter")
    sp.add_argument("--vendor", help="optional vendor filter")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]", help="optional aisle db_slug/label scope")
    sp.add_argument("--copos-db", help="CoPOS simulator SQLite DB")
    sp.add_argument("--spoilage-db", help="Spoilage Tracker SQLite path")
    sp.add_argument("--store", default=argparse.SUPPRESS,
                    help="bridge staging store SQLite DB (staged daily movement rows)")
    sp.add_argument("--today", help="as-of date YYYY-MM-DD")
    sp.add_argument("--limit", type=int, default=200, help="max top seller rows 1..500 (default 200)")
    sp.add_argument("--rows", type=int, default=30, help="text rows to print (default 30)")
    sp.add_argument("--out", help="write analytics JSON to path/file")
    sp.add_argument("--csv", help="write daily trend CSV to path/file")
    sp.add_argument("--csv-top", dest="csv_top", help="write top sellers CSV to path/file")
    sp.set_defaults(func=cmd_analytics)

    sp = sub.add_parser("daily-movement", help="show staged daily movement report totals/rows")
    common(sp)
    sp.add_argument("--date", help="period end date YYYY-MM-DD")
    sp.add_argument("--upc", help="filter rows to one item code/UPC")
    sp.set_defaults(func=cmd_daily_movement)

    sp = sub.add_parser("import-tlog", help="import transaction log files (txMMDDYY.TXT)")
    common(sp)
    sp.add_argument("files", nargs="+")
    sp.add_argument("--kind", default="tlog")
    sp.set_defaults(func=cmd_import_file, _forced_kind="tlog")

    sp = sub.add_parser("import-counts", help="import inventory count export (INYYYYMM.TXT) and compare")
    common(sp)
    sp.add_argument("files", nargs="+")
    sp.add_argument("--month", help="count month YYYY-MM to compare (default latest import)")
    sp.add_argument("--apply", action="store_true", help="set matched local quantities to counted values")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]",
                    help="only compare/apply these inventory database labels or slugs (default all)")
    sp.set_defaults(func=lambda a: _import_counts_dispatch(a, p))

    sp = sub.add_parser("import-file", help="import any CoPOS file (categories/pricing/sale/movement/counts/TLOG)")
    common(sp)
    sp.add_argument("files", nargs="+")
    sp.add_argument("--kind", help="force kind: items|categories|pricing|sale_file|movement|tlog|counts|location")
    sp.set_defaults(func=cmd_import_file)

    sp = sub.add_parser("counts", help="compare imported counts with local quantities")
    common(sp)
    sp.add_argument("--month", help="count month YYYY-MM")
    sp.add_argument("--apply", action="store_true", help="update local quantities to counted values")
    sp.add_argument("--db-scope", action="append", metavar="DB[,DB...]",
                    help="only compare/apply these inventory database labels or slugs (default all)")
    sp.set_defaults(func=cmd_counts)

    sp = sub.add_parser("report", help="sales/TLOG summary from the staging store")
    common(sp)
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("backups", help="list/restore/delete/prune reversible CoPOS import backups")
    common(sp)
    sp.add_argument("backup_action", nargs="?", default="list",
                    choices=["list", "restore", "delete", "prune"])
    sp.add_argument("backup_id", nargs="?")
    sp.add_argument("--keep", type=int, default=bk.KEEP_DEFAULT,
                    help="newest snapshots to keep per target when pruning (default 20)")
    sp.add_argument("--all", action="store_true", help="include pruned/deleted ledger rows")
    sp.set_defaults(func=cmd_backups)

    sp = sub.add_parser("mapping", help="show/extend category mappings for all local categories")
    common(sp)
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_mapping)

    args = p.parse_args(argv)
    if args.command == "import-tlog":
        args.kind = "tlog"
    return args.func(args) or 0


def _import_counts_dispatch(args, parser) -> int:
    # import counts files then compare/apply
    bdir = _barcode_dir(args)
    store = _store(args)
    try:
        for path in args.files:
            res = tr.import_counts_file(path, store)
            print(f"{os.path.basename(path)}: rows={res['rows']} month={res['count_month'] or '(none)'}")
        cat = tr.load_local_catalog(bdir)
        try:
            scope = tr.resolve_database_scope(cat, getattr(args, "db_scope", None))
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 2
        comp = tr.compare_counts(store, cat, count_month=args.month, db_slugs=scope)
        t = comp["totals"]
        print(f"Count month: {comp['count_month'] or '(none)'}  matched={t['matched']} "
              f"unknown={t['unknown']} variances={t['variance_rows']}  "
              f"local units={t['local_qty']:.0f} CoPOS units={t['copos_qty']:.0f}")
        for e in comp["entries"]:
            if e["status"] == "unknown":
                print(f"  {e['item_code']:<16} UNKNOWN CoPOS qty={e['copos_qty']:g}")
            elif e["status"] == "variance":
                print(f"  {e['item_code']:<16} {e['local']['db']:<20} local={e['local_qty']:g} "
                      f"copos={e['copos_qty']:g} delta={e['delta']:+g}")
        if args.apply:
            res = tr.apply_counts(comp, bdir, store)
            print(f"Applied quantities: {res['updated']} rows updated; backup {res['backup_dir']}")
        if args.json:
            _print_json(comp)
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
