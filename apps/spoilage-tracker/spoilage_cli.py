#!/usr/bin/env python3
"""Spoilage Tracker (CLI) — expiration-date log from the terminal.

Interactive mode scans a UPC/EAN as a typed line (keyboard-wedge scanners
send it followed by Enter), matches the code against the barcode-inventory
reference databases, and then logs a delivery entry (expiration date plus
shelf stock and backstock entered together; delivery adds to current stock).

    python3 spoilage_cli.py
    python3 spoilage_cli.py --reference-dir ../barcode-inventory/databases

Reports / inspection without scanning:

    python3 spoilage_cli.py --report            # coming week (7 days: today + 6)
    python3 spoilage_cli.py --report --days 5
    python3 spoilage_cli.py --list              # full status list
    python3 spoilage_cli.py --search milk
    python3 spoilage_cli.py --stats
    python3 spoilage_cli.py --export spoilage.csv

The GUI and web apps also provide Inventory check mode (shelf/backstock
physical counts split into expiration-date lots).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import date, datetime

from spoilage_db import (EXPORT_FIELDS, REPORT_DAYS, ReferenceCatalog,
                         SpoilageStore, build_entries, daily_report_text,
                         expiring_entries, export_rows, filter_entries,
                         group_entries, is_valid_gtin, normalize_code,
                         parse_date_input, parse_quantity, parse_split_quantity)
from spoilage_mail import (daily_email_due, frequency_label,
                           load_mail_config, schedule_due, send_report_email)
from spoilage_sync import (SyncError, cloud_configured, cloud_sync_now,
                           load_sync_config, sync_now)


def _fmt_table_row(entry: dict) -> str:
    stock = int(entry.get("remaining_quantity", entry.get("quantity", 0)))
    thrown = int(entry.get("thrown_away") or 0)
    stock_text = f"{stock}" + (f"(-{thrown})" if thrown else "")
    return (f"#{entry['id']:<4} {entry['expiration_date']}  "
            f"{entry['status']:<15} {stock_text:>8} "
            f"{entry.get('location', 'backstock'):<9} "
            f"{entry['upc']:<14} {entry['title'] or '(unknown product)'}"
            + (f" [{entry['source_db']}]" if entry["source_db"] else ""))


def _print_list(store, catalog, search="", source_db=None):
    rows = build_entries(store, catalog, source_db=source_db)
    rows = filter_entries(rows, search)
    groups = group_entries(rows)
    groups.sort(key=lambda r: (r.get("expiration_date") or "",
                               r.get("upc") or "", r.get("key") or ""))
    if not groups:
        print("No expiration entries.")
        return
    print(f"{'expires':<10} {'status':<15} {'stock':>5}  "
          f"{'shelf/back':<12} {'upc':<14} product")
    for g in groups:
        stock = int(g.get("remaining_quantity", g.get("quantity", 0)) or 0)
        thrown = int(g.get("thrown_away") or 0)
        stock_text = str(stock) + (f"(-{thrown})" if thrown else "")
        shelf = int(g.get("shelf_remaining") or 0)
        back = int(g.get("backstock_remaining") or 0)
        note = " ".join(str(g.get("note") or "").split())
        print(f"{g.get('expiration_date', ''):<10} {g.get('status', ''):<15} "
              f"{stock_text:>8}  {f'S {shelf} B {back}':<12} "
              f"{g.get('upc', ''):<14} "
              f"{g.get('title') or '(unknown product)'}"
              + (f" [{g['source_db']}]" if g.get("source_db") else "")
              + (f" · Note: {note}" if note else ""))


def _print_stats(store, days_ahead):
    s = store.stats(today=date.today(), days_ahead=days_ahead)
    print(f"Entries: {s['entries']} · Units: {s['units']} · "
          f"Expiring in ≤{days_ahead} days: {s['expiring']} "
          f"(today: {s['today']}) · Expired: {s['expired']}")


def _print_report(store, catalog, days_ahead, as_json=False, search="",
                  source_db=None):
    today = date.today()
    entries = expiring_entries(store, catalog, today=today,
                               days_ahead=days_ahead)
    entries = filter_entries(entries, search)
    if source_db:
        entries = [e for e in entries if e["source_db"] == source_db]
    if as_json:
        print(json.dumps(export_rows(entries), indent=2, ensure_ascii=False))
    else:
        print(daily_report_text(entries, today=today,
                                days_ahead=days_ahead), end="")


def _send_email_now(store, catalog, config_path=None) -> int:
    """Send the daily report email immediately (button / --email)."""
    cfg = load_mail_config(config_path)
    problems = cfg.problems()
    if problems:
        print("Email not configured: " + "; ".join(problems)
              + " — create spoilage-mail.json (see spoilage-mail.example.json).")
        return 1
    today = date.today()
    entries = expiring_entries(store, catalog, today=today,
                               days_ahead=REPORT_DAYS)
    try:
        res = send_report_email(cfg, entries, today=today,
                                days_ahead=REPORT_DAYS)
    except Exception as exc:
        print(f"Email failed: {exc}")
        return 1
    store.set_meta("last_daily_email_date", today.isoformat())
    store.set_meta("last_daily_email_at", datetime.now().isoformat(timespec="seconds"))
    print(f"Email sent: {res['subject']} → {res['sent_to']}")
    return 0


def _run_sync(store, catalog, config_path=None) -> int:
    """Sync desktop rows both ways with D1, then back up to the GitHub repo."""
    cfg = load_sync_config(config_path)
    ok = True
    cloud_on = cloud_configured(cfg)
    github_on = bool(cfg.configured and cfg.enabled and not cfg.problems())
    if not cloud_on and not github_on:
        print("Sync failed: Cloud sync not configured: "
              + "; ".join(cfg.problems() if cfg.problems() else
                          ["disabled in spoilage-sync.json"]))
        return 1
    if cloud_on:
        try:
            res = cloud_sync_now(config=cfg, store=store, catalog=catalog)
            applied = res.get("applied") or {}
            print(f"Cloud synced with {res['url']}: created {applied.get('created', 0)}, "
                  f"updated {applied.get('updated', 0)}, deleted {applied.get('deleted', 0)}, "
                  f"conflicts {applied.get('conflicts', 0)}; pulled new {res['inserted_local']}, "
                  f"pulled changes {res['updated_local']}, removed {res['removed_local']} "
                  f"({res['cloud_entries']} cloud entries)")
            for err in res.get("errors") or []:
                print(f"Cloud sync entry error: {err.get('error')}")
                ok = False
        except Exception as exc:
            print(f"Cloud sync failed: {exc}")
            ok = False
    if github_on:
        try:
            res = sync_now(config=cfg, store=store, catalog=catalog)
            print(f"Backup synced {len(res['files'])} files to {res['repo']} "
                  f"({res['report_count']} expiring items) at {res['uploaded_at']}")
        except Exception as exc:
            print(f"Backup sync failed: {exc}")
            ok = False
    return 0 if ok else 1


def daily_daemon(store, catalog) -> int:
    """Stay running; send the daily report email once per day at daily_time."""
    cfg = load_mail_config()
    problems = cfg.problems()
    if problems:
        print("Email not configured: " + "; ".join(problems))
        return 1
    print(f"Daily email daemon — {frequency_label(cfg.frequency)} at "
          f"{cfg.daily_time} to {', '.join(cfg.to_addrs)}. Ctrl+C to stop.")
    try:
        while True:
            cfg = load_mail_config()
            now = datetime.now()
            last = (store.get_meta("last_daily_email_at", "") or
                    store.get_meta("last_daily_email_date", "") or "")
            try:
                due = cfg.configured and schedule_due(
                    now, cfg.daily_time, cfg.frequency, last)
            except ValueError:
                due = False
            if due:
                rc = _send_email_now(store, catalog)
                if rc == 0:
                    print(f"[{now:%Y-%m-%d %H:%M}] report email sent.")
            time.sleep(20)
    except KeyboardInterrupt:
        print("\nDaemon stopped.")
        return 0


def _export(store, catalog, path, search="", source_db=None):
    rows = build_entries(store, catalog, source_db=source_db)
    rows = filter_entries(rows, search)
    rows.sort(key=lambda r: (r["expiration_date"], r["id"]))
    out = export_rows(rows)
    if path.lower().endswith(".json"):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=2, ensure_ascii=False)
    else:
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(EXPORT_FIELDS))
            writer.writeheader()
            writer.writerows(out)
    print(f"Exported {len(out)} entries to {path}")


HELP = """Commands while at the UPC> prompt:
  <UPC/EAN>                     match product, then log expiration date + stock
  list                          show the expiration status list
  report [days]                 coming week by default (today + 6 days; or N)
  stats                         totals
  search <text>                 search entries
  delete <id>                   delete an entry
  throw <id> <units>            mark units thrown away (0 clears; row struck through)
  export <file.csv|.json>       export all entries
  email                         send the expiring report email now
  sync                          upload the database to the cloud repo
  reference                     show reference databases
  help                          this message
  quit                          exit"""


def interactive(store, catalog) -> int:
    print("Spoilage Tracker — scan/type a UPC/EAN, then give its expiration "
          "date and stock.")
    print(f"Reference: {catalog.product_count} products from "
          f"{len(catalog.labels)} database(s) ({', '.join(catalog.labels) or 'none'})")
    print(f"Store: {store.path}\nType 'help' for commands.")
    while True:
        try:
            raw = input("UPC> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not raw:
            continue
        low = raw.lower()
        if low in ("quit", "exit", "q"):
            return 0
        if low == "help":
            print(HELP)
            continue
        if low == "list":
            _print_list(store, catalog)
            continue
        if low == "stats":
            _print_stats(store, REPORT_DAYS)
            continue
        if low == "reference":
            print(f"Reference dir: {catalog.reference_dir}")
            for label in catalog.labels:
                print(f"  {label}: {len(catalog.by_label.get(label, []))} products")
            for err in catalog.errors:
                print(f"  warning: {err}")
            continue
        if low.startswith("report"):
            parts = raw.split()
            days = REPORT_DAYS
            if len(parts) > 1:
                try:
                    days = max(0, int(parts[1]))
                except ValueError:
                    print("Usage: report [days]")
                    continue
            _print_report(store, catalog, days)
            continue
        if low.startswith("search"):
            query = raw[len("search"):].strip()
            _print_list(store, catalog, search=query)
            continue
        if low.startswith("delete"):
            parts = raw.split()
            if len(parts) != 2 or not parts[1].isdigit():
                print("Usage: delete <id>")
                continue
            if store.delete_entry(int(parts[1])):
                print(f"Deleted entry #{parts[1]}.")
            else:
                print(f"No entry #{parts[1]}.")
            continue
        if low.startswith("throw"):
            parts = raw.split()
            if (len(parts) != 3 or not parts[1].isdigit()
                    or not parts[2].isdigit()):
                print("Usage: throw <id> <units>")
                continue
            try:
                rec = store.update_entry(int(parts[1]),
                                         thrown_away=int(parts[2]))
            except ValueError as exc:
                print(f"Not updated: {exc}")
                continue
            if not rec:
                print(f"No entry #{parts[1]}.")
                continue
            if int(rec.get("thrown_away") or 0):
                print(f"Entry #{rec['id']}: {rec['thrown_away']} of "
                      f"{rec['quantity']} unit(s) marked thrown away.")
            else:
                print(f"Entry #{rec['id']}: thrown-away mark cleared.")
            continue
        if low.startswith("export"):
            parts = raw.split(maxsplit=1)
            if len(parts) != 2:
                print("Usage: export <file.csv|.json>")
                continue
            try:
                _export(store, catalog, parts[1])
            except OSError as exc:
                print(f"Export failed: {exc}")
            continue
        if low == "email":
            _send_email_now(store, catalog)
            continue
        if low == "sync":
            _run_sync(store, catalog)
            continue

        code = normalize_code(raw)
        if not code.isdigit():
            print(f"Ignored non-numeric input: {code!r}")
            continue
        if not is_valid_gtin(code):
            print(f"{code}: warning — GTIN check digit failed (possible mis-scan)")
        catalog.reload()
        product = catalog.lookup(code)
        if not product:
            print(f"{code}: not found in reference databases "
                  f"({catalog.reference_dir}) — no expiration logged.")
            continue
        print(f"Matched: {product['title'] or '(no title)'}"
              + (f" — {product['brand']}" if product["brand"] else "")
              + (f" [{product['source']}]" if product["source"] else ""))
        try:
            date_raw = input("Expiration date (YYYY-MM-DD): ")
            shelf_raw = input("Shelf stock: ")
            back_raw = input("Backstock: ")
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.")
            continue
        try:
            date_iso = parse_date_input(date_raw)
            shelf = parse_split_quantity(shelf_raw, "Shelf stock")
            backstock = parse_split_quantity(back_raw, "Backstock")
            if shelf + backstock <= 0:
                raise ValueError(
                    "Enter shelf stock or backstock units (at least one must be more than 0).")
            recs = store.add_delivery_entry(code, date_iso, shelf, backstock,
                                            product.get("source", ""))
        except ValueError as exc:
            print(f"Not logged: {exc}")
            continue
        split = " · ".join(
            f"{r['location']} {r['quantity']}" for r in recs)
        print(f"Logged {len(recs)} lot(s): {product['title'] or code} — "
              f"expires {date_iso} · {split}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Spoilage Tracker CLI — log expiration dates and incoming "
                    "stock for existing barcode-inventory products.")
    parser.add_argument("--store", help="spoilage SQLite file "
                        "(default: spoilage.db next to the scripts)")
    parser.add_argument("--reference-dir", help="folder with the scanner app's "
                        "product databases")
    parser.add_argument("--report", action="store_true",
                        help="print the expiring report (today + next N days)")
    parser.add_argument("--days", type=int, default=REPORT_DAYS,
                        help="days ahead for --report (default 6 → 7-day week)")
    parser.add_argument("--json", action="store_true",
                        help="with --report: print JSON instead of text")
    parser.add_argument("--list", action="store_true",
                        help="print the expiration status list")
    parser.add_argument("--search", default="",
                        help="filter --list / --report / --export by text")
    parser.add_argument("--source", help="filter by reference database label")
    parser.add_argument("--stats", action="store_true", help="print totals")
    parser.add_argument("--export", metavar="FILE",
                        help="export entries (.csv or .json)")
    parser.add_argument("--email", action="store_true",
                        help="send the daily expiring-report email now")
    parser.add_argument("--daemon", action="store_true",
                        help="stay running and send the daily email once a "
                             "day at the configured daily_time")
    parser.add_argument("--sync", action="store_true",
                        help="sync entries both ways with the web D1 database "
                             "and back up spoilage.db to the GitHub data repo")
    parser.add_argument("--mail-config", help="path to spoilage-mail.json")
    parser.add_argument("--sync-config", help="path to spoilage-sync.json")
    args = parser.parse_args(argv)

    store = SpoilageStore(args.store)
    catalog = ReferenceCatalog(args.reference_dir)
    try:
        if args.report:
            _print_report(store, catalog, args.days, args.json,
                          args.search, args.source)
            return 0
        if args.list:
            _print_list(store, catalog, args.search, args.source)
            return 0
        if args.stats:
            _print_stats(store, args.days)
            return 0
        if args.export:
            _export(store, catalog, args.export, args.search, args.source)
            return 0
        if args.email:
            return _send_email_now(store, catalog, args.mail_config)
        if args.sync:
            return _run_sync(store, catalog, args.sync_config)
        if args.daemon:
            return daily_daemon(store, catalog)
        return interactive(store, catalog)
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
