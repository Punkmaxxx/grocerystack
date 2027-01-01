#!/usr/bin/env python3
"""copos-sim CLI - headless control of the clean-room CoPOS simulator.

Two data sources (switch with --source):

  copos (default)  the simulator's own CoPOS SQLite database (read/write)
  app              read-only CoPOS-style view over barcode-inventory databases

Examples
--------
    python3 copos_sim_cli.py --db /tmp/copos.db init --demo
    python3 copos_sim_cli.py --db /tmp/copos.db list-items --search chips
    python3 copos_sim_cli.py --db /tmp/copos.db import /path/to/ITEMS001.TXT
    python3 copos_sim_cli.py --db /tmp/copos.db import /path/to/databasedec2026.xlsx
    python3 copos_sim_cli.py --db /tmp/copos.db export items /tmp/out/ITEMS001.TXT
    python3 copos_sim_cli.py --db /tmp/copos.db sale 012000161155:1 400123460001:2
    python3 copos_sim_cli.py --db /tmp/copos.db export tlog /tmp/out/tx122626.txt
    python3 copos_sim_cli.py sources
    python3 copos_sim_cli.py --source app --app-db ../barcode-inventory/databases list-items
    python3 copos_sim_cli.py --source app --app-db ../barcode-inventory/databases export items out.txt
    python3 copos_sim_cli.py --db /tmp/copos.db report recap --date 2026-12-19
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import copos_codec as codec
from copos_sim_db import CoPOSSim, today_iso
from copos_sources import AppCatalogSource, SourceUnavailable, default_app_db_dir

DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "copos-sim.db")


def _db_path(args) -> str:
    return getattr(args, "db", None) or DEFAULT_DB


def _source(args):
    if getattr(args, "source", "copos") == "app":
        return AppCatalogSource(getattr(args, "app_db", None) or default_app_db_dir())
    return CoPOSSim(_db_path(args))


def _writable(src, action: str) -> bool:
    if getattr(src, "read_only", False):
        print(f"ERROR: {action} requires CoPOS database mode (--source copos); "
              "App database mode is read-only.")
        return False
    return True


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def cmd_init(args) -> int:
    sim = _source(args)
    try:
        if not _writable(sim, "init"):
            return 1
        if args.demo:
            seed = sim.seed_dirty_demo(today=args.today or None)
            print(f"Seeded dirty demo data in {sim.path}: {seed.get('items')} items, "
                  f"{seed.get('categories')} categories, {seed.get('locations')} locations, "
                  f"{len(seed.get('sales', []))} sales, {len(seed.get('returns', []))} returns")
            if seed.get("sale_error"):
                print(f"  sale seed error: {seed['sale_error']}")
        else:
            print(f"Initialised empty CoPOS simulator at {sim.path} ({sim.item_count()} items)")
    finally:
        sim.close()
    return 0


def cmd_reset(args) -> int:
    sim = _source(args)
    try:
        if not _writable(sim, "reset"):
            return 1
        sim.reset()
        print(f"Cleared all data in {sim.path}")
    finally:
        sim.close()
    return 0


def cmd_import(args) -> int:
    sim = _source(args)
    try:
        if not _writable(sim, "import"):
            return 1
        rc = 0
        for path in args.files:
            res = sim.import_file(path)
            kind = res.get("kind", "?")
            if res.get("error"):
                print(f"{os.path.basename(path)}: ERROR {res['error']}")
                rc = 1
                continue
            detail = ", ".join(f"{k}={v}" for k, v in res.items()
                               if k not in ("kind", "errors") and not isinstance(v, (list, dict)))
            print(f"{os.path.basename(path)}: {kind} imported ({detail})")
            for err in res.get("errors", [])[:10]:
                print(f"  note: {err}")
            if res.get("unknown"):
                print(f"  unknown codes: {', '.join(str(x) for x in res['unknown'][:10])}")
            if args.json:
                print(json.dumps(res, indent=2, default=str))
        return rc
    finally:
        sim.close()


def cmd_export(args) -> int:
    src = _source(args)
    try:
        kind = args.kind
        if kind == "items":
            out = args.out or "ITEMS001.TXT"
            _write(out, src.export_items_text())
        elif kind == "categories":
            out = args.out or "ITMCAT.TXT"
            _write(out, src.export_categories_text())
        elif kind == "pricing":
            out = args.out or "IPTMP001.TXT"
            _write(out, src.export_pricing_text())
        elif kind == "movement":
            out = args.out or "MOVEMENT.TXT"
            _write(out, src.export_movement_text())
        elif kind == "daily":
            if not hasattr(src, "export_daily_movement_text"):
                print("ERROR: daily movement export requires CoPOS database mode.")
                return 1
            out = args.out or "DAILYMOVEMENT.TXT"
            _write(out, src.export_daily_movement_text(
                getattr(args, "from_date", None) or None, getattr(args, "to_date", None) or None))
        elif kind == "counts":
            month = args.month or today_iso()[:7]
            out = args.out or f"IN{month.replace('-', '')}.TXT"
            _write(out, src.export_counts_text(month))
        elif kind == "tlog":
            date = args.date or src.latest_sale_date()
            out = args.out or f"tx{date[5:7]}{date[8:10]}{date[2:4]}.txt"
            try:
                text = src.export_tlog_text(date)
            except SourceUnavailable as exc:
                print(f"ERROR: {exc}")
                return 1
            _write(out, text)
        else:
            print(f"unknown export kind: {kind}")
            return 1
        print(f"Wrote {kind} to {out} ({os.path.getsize(out)} bytes)")
        if args.json:
            print(json.dumps({"kind": kind, "out": os.path.abspath(out)}, indent=2))
        return 0
    finally:
        src.close()


def cmd_list_items(args) -> int:
    src = _source(args)
    try:
        rows = src.list_items(args.search or "", limit=getattr(args, "limit", None))
        print(f"{len(rows)} item(s):")
        for r in rows:
            keys = r.keys() if hasattr(r, "keys") else r
            src_txt = f" src={r['source_db']}" if "source_db" in keys else ""
            brand = (r["brand_display"] if isinstance(r, dict) and r.get("brand_display")
                     else r["brand_code"]) or ""
            price = r["unit_srp"] if r["unit_srp"] is not None else ""
            print(f"  {r['code']:<16} {r['description'][:34]:<34} cat={r['category_code'] or '-':<8} "
                  f"dept={r['department'] or '-':<3} brand={brand[:10]:<10} "
                  f"srp={price if price != '' else '-':<7} "
                  f"qoh={r['qty_on_hand'] if r['qty_on_hand'] is not None else 0:<5g} "
                  f"active={r['active']} int={r['item_int']}{src_txt}")
    finally:
        src.close()
    return 0


def cmd_show_item(args) -> int:
    src = _source(args)
    try:
        row = src.find_item(args.code, include_inactive=True)
        if row is None:
            print(f"No item found for code {args.code}")
            return 1
        keys = row.keys() if hasattr(row, "keys") else row
        for k in keys:
            v = row[k]
            if v not in (None, ""):
                print(f"{k:<22} {v}")
    finally:
        src.close()
    return 0


def cmd_categories(args) -> int:
    src = _source(args)
    try:
        rows = src.list_categories()
        print(f"{len(rows)} categor{'y' if len(rows) == 1 else 'ies'}:")
        for r in rows:
            print(f"  {r['code']:<10} int={r['category_int']:<3} food={r['food_item']} rw={r['random_weight']} "
                  f"margin={r['margin']} {r['description']}")
    finally:
        src.close()
    return 0


def _parse_sale_lines(items: list[str]) -> list[dict]:
    out = []
    for spec in items:
        if ":" in spec:
            code, qty = spec.rsplit(":", 1)
            out.append({"code": code, "qty": float(qty)})
        else:
            out.append({"code": spec, "qty": 1})
    return out


def cmd_sale(args) -> int:
    sim = _source(args)
    try:
        if not _writable(sim, "sale"):
            return 1
        res = sim.register_sale(
            _parse_sale_lines(args.items), cashier=args.cashier or "BR",
            member_no=args.member or "", tender=args.tender or "cash",
            register_no=args.register or "1", sale_date=args.date or None)
        print(f"Sale #{res['sale_no']} on {res['sale_date']}: "
              f"gross={res['gross_sale']:.2f} discount={res['total_discount']:.2f} "
              f"tax={res['sales_tax']:.2f} total={res['total_sale']:.2f} "
              f"net={res['net_sale']:.2f} items={res['items_count']}")
        for l in res["lines"]:
            print(f"  {l['item_code']:<16} {l['description'][:34]:<34} qty={l['qty']:g} "
                  f"price={l['price']:.2f} ext={l['extension']:.2f}")
    finally:
        sim.close()
    return 0


def cmd_return(args) -> int:
    sim = _source(args)
    try:
        if not _writable(sim, "return"):
            return 1
        res = sim.register_return(
            _parse_sale_lines(args.items), cashier=args.cashier or "BR",
            register_no=args.register or "1", return_date=args.date or None,
            method=args.method or 1)
        print(f"Return #{res['return_no']} on {res['return_date']}: "
              f"gross={res['gross_return']:.2f} tax={res['sales_tax']:.2f} "
              f"net={res['net_return']:.2f} items={res['items_count']}")
        for l in res["lines"]:
            print(f"  {l['item_code']:<16} {l['description'][:34]:<34} qty={l['qty']:g} "
                  f"price={l['price']:.2f} ext={l['extension']:.2f}")
    finally:
        sim.close()
    return 0


def cmd_count(args) -> int:
    sim = _source(args)
    try:
        if not _writable(sim, "count"):
            return 1
        res = sim.record_count(args.code, args.qty, month=args.month or None)
        print(f"Counted {res['code']} ({res['description'][:30]}): qty={res['qty']:g} "
              f"month={res['month']}")
    finally:
        sim.close()
    return 0


def cmd_summary(args) -> int:
    src = _source(args)
    try:
        s = src.sales_summary(args.date or None)
        extra = ""
        if getattr(src, "read_only", False):
            extra = f"\nSource: App database (READ-ONLY) — {src.summary_line()}"
        elif hasattr(src, "summary_line"):
            extra = f"\nSource: CoPOS database — {src.path}"
        print(f"Items: {src.item_count()}  Categories: {src.category_count()}  "
              f"Sales: {s['sales_count']}  Returns: {s['return_count']}  "
              f"Net total: {s['sales_total'] - s['returns_total']:.2f}  Tax: {s['sales_tax']:.2f}{extra}")
    finally:
        src.close()
    return 0


def cmd_sources(args) -> int:
    dbp = _db_path(args)
    app_dir = getattr(args, "app_db", None) or default_app_db_dir()
    print(f"Active source : {'app' if args.source == 'app' else 'copos'}")
    if os.path.isfile(dbp):
        sim = CoPOSSim(dbp)
        try:
            print(f"CoPOS database: {dbp} — {sim.item_count()} items, "
                  f"{sim.category_count()} categories, sales {sim.sales_summary()['sales_count']} "
                  f"(read/write)")
        finally:
            sim.close()
    else:
        print(f"CoPOS database: {dbp} — (not initialized yet; run init)")
    try:
        app = AppCatalogSource(app_dir)
        try:
            dbs = len([d for d in app.databases if not d.get("error")])
            print(f"App databases : {app_dir} — {app.item_count()} view items / "
                  f"{app.raw_product_count} product rows from {dbs} database(s), "
                  f"{app.category_count()} categories (read-only)")
            for d in app.databases:
                if d.get("error"):
                    print(f"  ! {d.get('label')}: {d['error']}")
        finally:
            app.close()
    except FileNotFoundError as exc:
        print(f"App databases : {app_dir} — MISSING ({exc})")
    return 0


def cmd_report(args) -> int:
    src = _source(args)
    try:
        kind = args.kind
        kwargs = {"date_from": args.date_from or None, "date_to": args.date_to or None}
        if kind == "recap":
            text = src.sales_recap_text(**kwargs)
        elif kind == "dept":
            text = src.department_sales_text(**kwargs)
        elif kind == "returns":
            text = src.returns_report_text(**kwargs)
        elif kind == "top":
            text = src.top_items_report_text(limit=args.limit or 15, **kwargs)
        elif kind == "valuation":
            text = src.inventory_valuation_text()
        elif kind == "missing-cost":
            text = src.items_missing_cost_text()
        elif kind == "on-sale":
            text = src.items_on_sale_text(args.date_from or None)
        else:
            print(f"unknown report: {kind}")
            return 1
        print(text, end="")
        if args.json:
            print(json.dumps({"kind": kind, "text": text}, indent=2))
        return 0
    finally:
        src.close()


def cmd_detect(args) -> int:
    for path in args.files:
        print(f"{os.path.basename(path)}\t{codec.detect_kind(path)}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="copos-sim", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", help="simulator SQLite database file (default ./copos-sim.db)")
    p.add_argument("--source", choices=["copos", "app"], default="copos",
                   help="data source: copos = simulator DB (read/write, default); "
                        "app = read-only view of barcode-inventory databases")
    p.add_argument("--app-db", help="barcode-inventory databases folder "
                                    "(default ../barcode-inventory/databases or $BARCODE_DB_DIR)")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("init", help="create/initialise the database; --demo seeds dirty test data")
    common(sp)
    sp.add_argument("--demo", action="store_true")
    sp.add_argument("--today", help="override demo date YYYY-MM-DD")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("reset", help="clear all simulator data")
    common(sp)
    sp.set_defaults(func=cmd_reset)

    sp = sub.add_parser("import", help="import CoPOS files by detected kind (TXT/TSV or Item Database .xlsx)")
    common(sp)
    sp.add_argument("files", nargs="+")
    sp.set_defaults(func=cmd_import)

    sp = sub.add_parser("export", help="export CoPOS-format files (works in both sources)")
    common(sp)
    sp.add_argument("kind", choices=["items", "categories", "pricing", "movement", "daily", "counts", "tlog"])
    sp.add_argument("out", nargs="?")
    sp.add_argument("--month", help="count month YYYY-MM")
    sp.add_argument("--date", help="transaction-log date / on-sale date YYYY-MM-DD")
    sp.add_argument("--from-date", help="daily movement From Date YYYY-MM-DD")
    sp.add_argument("--to-date", help="daily movement Thru Date YYYY-MM-DD")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("list-items", help="list/search items")
    common(sp)
    sp.add_argument("--search", default="")
    sp.add_argument("--limit", type=int, default=None)
    sp.set_defaults(func=cmd_list_items)

    sp = sub.add_parser("show-item", help="show every field of one item")
    common(sp)
    sp.add_argument("code")
    sp.set_defaults(func=cmd_show_item)

    sp = sub.add_parser("categories", help="list categories")
    common(sp)
    sp.set_defaults(func=cmd_categories)

    sp = sub.add_parser("sale", help="ring a sale: CODE[:QTY] ... (CoPOS source only)")
    common(sp)
    sp.add_argument("items", nargs="+")
    sp.add_argument("--cashier", default="BR")
    sp.add_argument("--member", default="")
    sp.add_argument("--tender", default="cash")
    sp.add_argument("--register", default="1")
    sp.add_argument("--date")
    sp.set_defaults(func=cmd_sale)

    sp = sub.add_parser("return", help="ring a return: CODE[:QTY] ... (CoPOS source only)")
    common(sp)
    sp.add_argument("items", nargs="+")
    sp.add_argument("--cashier", default="BR")
    sp.add_argument("--register", default="1")
    sp.add_argument("--date")
    sp.add_argument("--method", type=int, default=1)
    sp.set_defaults(func=cmd_return)

    sp = sub.add_parser("count", help="enter a periodic count: CODE QTY (CoPOS source only)")
    common(sp)
    sp.add_argument("code")
    sp.add_argument("qty")
    sp.add_argument("--month", help="count month YYYY-MM (default current month)")
    sp.set_defaults(func=cmd_count)

    sp = sub.add_parser("summary", help="sales/item counts overview")
    common(sp)
    sp.add_argument("--date")
    sp.set_defaults(func=cmd_summary)

    sp = sub.add_parser("sources", help="show both data sources and which is active")
    common(sp)
    sp.set_defaults(func=cmd_sources)

    sp = sub.add_parser("report", help="print a CoPOS-style report")
    common(sp)
    sp.add_argument("kind", choices=["recap", "dept", "returns", "top", "valuation",
                                     "missing-cost", "on-sale"])
    sp.add_argument("--from", dest="date_from", help="from date (default latest sale date)")
    sp.add_argument("--to", dest="date_to", help="to date")
    sp.add_argument("--limit", type=int, default=15)
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("detect", help="detect the CoPOS kind of files")
    common(sp)
    sp.add_argument("files", nargs="+")
    sp.set_defaults(func=cmd_detect)

    args = p.parse_args(argv)
    try:
        return args.func(args) or 0
    except SourceUnavailable as exc:
        print(f"ERROR: {exc}")
        return 1
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
