#!/usr/bin/env python3
"""Barcode inventory CLI (batch / terminal mode).

Works with a standard wireless barcode scanner in HID / keyboard-wedge
mode: with this program's prompt focused, every scan types the UPC digits
followed by Enter, which is read as one input line.

Databases are labeled (for example, one per grocery-store aisle). Each
label is a separate SQLite file in the ``databases/`` folder next to this
script, named after the label: ``Canned Goods`` -> ``databases/canned-goods.db``.
Use ``--label`` to pick one, or an explicit ``--db PATH`` for a file
outside the labeled folder. With neither option, the ``default`` database
is used (an existing ``inventory.db`` next to the scripts, if present).

Modes:
  Interactive (default)  python3 barcode_scanner.py [--label AISLE | --db PATH]
      Type/paste codes at the UPC> prompt, or use commands:
      list | stats | search <text> | qty <code> <n> | delete <code> |
      refresh <code> | export <file.csv|file.json> | databases |
      new <label> | use <label> | help | quit
  One-shot               python3 barcode_scanner.py [--label AISLE] 012000161155 ...
  Export / stats         python3 barcode_scanner.py --label Beverages --export out.csv
                         python3 barcode_scanner.py --label Beverages --stats
  All databases          python3 barcode_scanner.py --databases
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from inventory_db import (ALL_FIELDS, DatabaseRegistry, InventoryDB,
                          csv_safe, display_label, gs1_verified_url,
                          is_valid_gtin, lookup_and_report, normalize_code,
                          slugify)

HELP = """Commands:
  <UPC/EAN digits>        record a scan (looks up product info if new/unknown)
  list                    list all products in the current database
  stats                   show totals for the current database
  search <text>           search UPC/title/brand/category
  qty <code> <number>     set quantity on hand
  delete <code>           remove a product
  refresh <code>          re-fetch online product info (quantity unchanged)
  gs1 <code>              print the GS1 Verified lookup URL (GTIN-14 padded)
  export <file.csv|json>  export the current database
  databases               list all labeled databases with their totals
  new <label>             create (if needed) and switch to a labeled database
  use <label>             switch to an existing labeled database
  help                    this text
  quit / exit             leave
"""

USAGE = {
    "qty": "qty <code> <number>",
    "delete": "delete <code>",
    "refresh": "refresh <code>",
    "gs1": "gs1 <code>",
    "export": "export <file.csv|file.json>",
    "new": "new <label>",
    "use": "use <label>",
}


def _warn(code: str) -> str:
    return "" if is_valid_gtin(code) else "  [warning: GTIN check digit failed]"


def process_code(db: InventoryDB, code: str) -> dict | None:
    """Record one scan: look up online info if needed, then store/+1."""
    code = normalize_code(code)
    if not code:
        return None
    if not code.isdigit():
        print(f"  ignored non-numeric input: {code!r}")
        return None

    existing = db.get(code)
    if existing and existing["lookup_status"] == "found":
        rec = db.record_scan(code, None, [], 1)
        print(f"{code}  +1 -> qty {rec['quantity_on_hand']}  "
              f"{rec['title'] or '(no title)'}{_warn(code)}")
        return rec

    print(f"{code}  looking up...{_warn(code)}")
    info, hits = lookup_and_report(code)
    rec = db.record_scan(code, info, hits, 1)
    if info.get("lookup_status") == "found":
        parts = [f"title: {rec['title'] or '(no title)'}"]
        if rec["brand"]:
            parts.append(f"brand: {rec['brand']}")
        if rec["size"]:
            parts.append(f"size: {rec['size']}")
        if rec["category"]:
            parts.append(f"category: {rec['category']}")
        if rec["gpc_category"]:
            parts.append(f"GS1 category: {rec['gpc_category']}")
        print("  " + " | ".join(parts))
    else:
        print("  no online match - saved as unknown (re-scan later to retry)")
        print(f"  GS1 manual lookup: {gs1_verified_url(code)}")
    return rec


def refresh_code(db: InventoryDB, code: str) -> None:
    code = normalize_code(code)
    if not code.isdigit():
        print(f"  ignored non-numeric input: {code!r}")
        return
    print(f"{code}  refreshing online info...")
    info, hits = lookup_and_report(code)
    rec = db.record_scan(code, info, hits, 0, history=False)
    status = "found" if info.get("lookup_status") == "found" else "still unknown"
    print(f"  {status}: {rec['title'] or '(no title)'}")


def print_rows(rows: list[dict]) -> None:
    if not rows:
        print("  (no products)")
        return
    for r in rows:
        print(f"{r['upc']:<16} qty={r['quantity_on_hand']:<4} "
              f"{r['lookup_status']:<10} {(r['title'] or '(unknown)')[:48]:<48} "
              f"{(r['brand'] or '')[:30]}")


def print_stats(db: InventoryDB, label: str | None = None) -> None:
    s = db.stats()
    where = f"Database '{label}': " if label else ""
    print(f"{where}Products: {s['products']}  Identified online: {s['identified']}  "
          f"Units on hand: {s['units']}")


def print_databases(registry: DatabaseRegistry,
                    current_label: str | None = None) -> None:
    rows = registry.total_stats()
    if not rows:
        print("(no labeled databases yet - use --label NAME or the "
              "'new NAME' command)")
        return
    cur = slugify(current_label) if current_label else None
    for label, s in rows:
        marker = " *" if cur and slugify(label) == cur else ""
        print(f"{label}{marker}: {s['products']} products, "
              f"{s['identified']} identified, {s['units']} units")


def export_db(db: InventoryDB, path: str) -> None:
    rows = db.all_products()
    if path.lower().endswith(".json"):
        Path(path).write_text(json.dumps(rows, indent=2, ensure_ascii=False),
                              encoding="utf-8")
    else:
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(ALL_FIELDS),
                                    extrasaction="ignore")
            writer.writeheader()
            writer.writerows({k: csv_safe(v) for k, v in row.items()}
                             for row in rows)
    print(f"Exported {len(rows)} products to {path}")


def open_for_args(registry: DatabaseRegistry, args) -> tuple[InventoryDB, str]:
    """Resolve --db / --label / default into (open db, display label)."""
    if args.db and args.label:
        raise ValueError("--db and --label cannot be used together")
    if args.label:
        db = registry.open(args.label)
        return db, display_label(slugify(args.label))
    if args.db:
        db = registry.open_path(args.db)
        return db, DatabaseRegistry.label_for_path(args.db)
    db = registry.default_db()
    return db, display_label("default")


def switch_database(db: InventoryDB, registry: DatabaseRegistry,
                    label: str, create: bool) -> tuple[InventoryDB, str]:
    """Close the current database and open another labeled one."""
    if not create and not registry.exists(label):
        known = ", ".join(registry.list_labels()) or "(none)"
        raise ValueError(f"no database labeled '{label}' (known: {known})")
    db.close()
    new_db = registry.open(label)
    return new_db, display_label(slugify(label))


def interactive(db: InventoryDB, registry: DatabaseRegistry | None = None,
                label: str | None = None) -> InventoryDB:
    """Run the scan prompt. Returns the (possibly switched) open database;
    the caller closes it."""
    if registry is None:
        registry = DatabaseRegistry()
    if label is None:
        label = DatabaseRegistry.label_for_path(db.path)
    print("Barcode Inventory - interactive mode")
    print(f"Database: {label} ({db.path})")
    print("Scan codes with the barcode reader (focus the prompt), "
          "or type a UPC and press Enter.")
    print("Type 'help' for commands, 'quit' to exit.\n")
    print_stats(db, label)
    while True:
        try:
            line = input("UPC> ").strip()
        except EOFError:
            print("\nbye")
            break
        except KeyboardInterrupt:
            print("\nbye")
            break
        if not line:
            continue
        parts = line.split()
        cmd = parts[0].lower()
        if cmd in ("quit", "exit", "q"):
            print("bye")
            break
        elif cmd == "help":
            print(HELP)
        elif cmd == "stats":
            print_stats(db, label)
        elif cmd == "list":
            print_rows(db.all_products())
        elif cmd == "search":
            print_rows(db.search(" ".join(parts[1:])))
        elif cmd == "qty" and len(parts) == 3:
            try:
                db.set_quantity(normalize_code(parts[1]), int(parts[2]))
                print(f"  quantity set for {parts[1]}")
            except ValueError:
                print("  usage: qty <code> <number>")
        elif cmd == "delete" and len(parts) == 2:
            code = normalize_code(parts[1])
            print(f"  deleted {code}" if db.delete(code) else f"  {code} not found")
        elif cmd == "refresh" and len(parts) == 2:
            refresh_code(db, parts[1])
        elif cmd == "gs1" and len(parts) == 2:
            print(f"  {gs1_verified_url(parts[1])}")
        elif cmd == "export" and len(parts) == 2:
            export_db(db, parts[1])
        elif cmd == "databases":
            print_databases(registry, label)
        elif cmd == "new" and len(parts) >= 2:
            new_label = " ".join(parts[1:])
            try:
                db, label = switch_database(db, registry, new_label, create=True)
            except ValueError as exc:
                print(f"  {exc}")
                continue
            print(f"  switched to database '{label}' ({db.path})")
            print_stats(db, label)
        elif cmd == "use" and len(parts) >= 2:
            wanted = " ".join(parts[1:])
            try:
                db, label = switch_database(db, registry, wanted, create=False)
            except ValueError as exc:
                print(f"  {exc}")
                continue
            print(f"  switched to database '{label}' ({db.path})")
            print_stats(db, label)
        elif cmd in USAGE:
            # A known command invoked with the wrong number of arguments.
            # Without this, bare words like "delete" fall through to barcode
            # processing and print a confusing "ignored non-numeric" warning.
            print(f"  usage: {USAGE[cmd]}")
        elif len(parts) == 1 and parts[0].isdigit():
            process_code(db, parts[0])
        elif len(parts) == 1:
            print(f"  unknown command: {parts[0]!r} - type 'help'")
        else:
            print("  unknown command - type 'help'")
    return db


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Barcode inventory logger (CLI / batch mode)")
    parser.add_argument("--db", default=None,
                        help="SQLite database file path (overrides --label)")
    parser.add_argument("--label", default=None, metavar="NAME",
                        help="labeled database to use, e.g. one aisle per "
                             "label: --label \"Canned Goods\" "
                             "(creates databases/canned-goods.db if needed). "
                             "Default: the 'default' database.")
    parser.add_argument("--export", metavar="FILE",
                        help="export inventory to FILE (.csv or .json) and exit")
    parser.add_argument("--stats", action="store_true",
                        help="print inventory totals and exit")
    parser.add_argument("--databases", action="store_true",
                        help="list all labeled databases with totals and exit")
    parser.add_argument("--search", metavar="TEXT",
                        help="search products and exit")
    parser.add_argument("--gs1", metavar="CODE",
                        help="print the GS1 Verified lookup URL (GTIN-14 "
                             "zero-padded) for CODE and exit")
    parser.add_argument("codes", nargs="*",
                        help="UPC/EAN codes to record in one-shot mode")
    args = parser.parse_args()

    if args.db and args.label:
        parser.error("--db and --label cannot be used together")

    if args.gs1:
        print(gs1_verified_url(args.gs1))
        return

    registry = DatabaseRegistry()
    if args.databases:
        print_databases(registry)
        return

    try:
        db, label = open_for_args(registry, args)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        if args.stats:
            print_stats(db, label)
        elif args.search is not None:
            print_rows(db.search(args.search))
        elif args.export:
            export_db(db, args.export)
        elif args.codes:
            for code in args.codes:
                process_code(db, code)
            print_stats(db, label)
        else:
            db = interactive(db, registry, label)
    finally:
        db.close()


if __name__ == "__main__":
    main()
