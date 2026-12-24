#!/usr/bin/env python3
"""Optional demo-data helper for the PySide6 Barcode Inventory port.

Copies sibling upstream SQLite databases into the git-ignored local
``apps/inventory/data/`` folder using SQLite's backup API (never symlinks or
direct file copies).  The upstream files are opened read-only; every port
write lands inside ``data/``.  Nothing here is committed and the app does not
run this automatically.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent  # barcode-inventory repo root
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from suiteqt.upstream import repo_dir  # noqa: E402

SRC_DB_DIR = repo_dir("inventory") / "databases"
SRC_SPOILAGE_DB = repo_dir("spoilage") / "spoilage.db"
DST_DATA = REPO / "data"
DST_DB_DIR = DST_DATA / "databases"


def backup_db(src: Path, dst: Path) -> None:
    """Consistent online copy of a SQLite DB via the backup API (read-only source)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    src_con = sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)
    dst_con = sqlite3.connect(str(dst))
    try:
        with dst_con:
            src_con.backup(dst_con)
    finally:
        src_con.close()
        dst_con.close()


def copy_sibling_databases(src_dir: Path, dst_dir: Path, force: bool = False) -> int:
    if not src_dir.is_dir():
        raise SystemExit(f"Source databases folder not found: {src_dir}")
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for src in sorted(src_dir.glob("*.db")):
        dst = dst_dir / src.name
        if dst.exists() and not force:
            continue
        backup_db(src, dst)
        copied += 1
    for meta_name in ("order.json", "categories.json"):
        src = src_dir / meta_name
        if src.is_file():
            json.loads(src.read_text(encoding="utf-8"))  # validate JSON first
            dst = dst_dir / meta_name
            if force or not dst.exists():
                dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return copied


def copy_spoilage_db(src: Path, dst: Path, force: bool = False) -> bool:
    if not src.is_file():
        raise SystemExit(f"Spoilage database not found: {src}")
    if dst.exists() and not force:
        return False
    backup_db(src, dst)
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true",
                        help="overwrite existing copies in data/")
    parser.add_argument("--spoilage", action="store_true",
                        help="also copy the sibling spoilage-tracker/spoilage.db "
                             "to data/spoilage-demo.db")
    args = parser.parse_args(argv)
    copied = copy_sibling_databases(SRC_DB_DIR, DST_DB_DIR, force=args.force)
    print(f"Copied {copied} database file(s) into {DST_DB_DIR}")
    if args.spoilage:
        ok = copy_spoilage_db(SRC_SPOILAGE_DB, DST_DATA / "spoilage-demo.db",
                              force=args.force)
        print("Spoilage demo store copied." if ok
              else "Spoilage demo store already present (use --force to refresh).")
    print("These copies live under data/ (git-ignored); the repo's real databases/ stay untouched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
