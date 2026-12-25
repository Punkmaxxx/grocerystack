#!/usr/bin/env python3
"""Repair doubled-key barcode scans already stored in an aisle SQLite DB.

Usage:
  python3 repair_doubled_scans.py --db databases/register.db            # dry run
  python3 repair_doubled_scans.py --db databases/register.db --apply    # backup + repair
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inventory_db  # noqa: E402


def backup_db(db_path: Path) -> Path:
    bdir = db_path.parent.parent / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = bdir / f"pre-doubled-scan-repair-{db_path.stem}-{stamp}.db"
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True, help="path to an aisle inventory .db file")
    ap.add_argument("--apply", action="store_true", help="backup then apply repairs")
    args = ap.parse_args(argv)
    db_path = Path(args.db).expanduser()
    if not db_path.is_file():
        print(f"ERROR: database not found: {db_path}", file=sys.stderr)
        return 2
    backup = None
    if args.apply:
        backup = backup_db(db_path)
        print(f"backup: {backup}")
    db = inventory_db.InventoryDB(str(db_path))
    try:
        summary = inventory_db.repair_doubled_upcs(db, apply=args.apply)
    finally:
        db.close()
    print(f"rows before: {summary['rows_before']} | doubled codes: {summary['found']}")
    if args.apply:
        print(f"renamed: {summary['renamed']} | merged: {summary['merged']} | "
              f"failed: {summary['failed']} | rows after: {summary['rows_after']}")
    else:
        print("dry run only — re-run with --apply to repair (backup is written first)")
    for ex in summary.get("examples", [])[:5]:
        print(f"  {ex['bad']} -> {ex['good']}")
    return 0 if summary.get("failed", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
