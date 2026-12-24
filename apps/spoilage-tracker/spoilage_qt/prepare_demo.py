#!/usr/bin/env python3
"""Prepare safe demo data for the PySide6 prototype.

Copies (via SQLite backup API, never symlinks):
  • ../spoilage-tracker/spoilage.db  → ./data/spoilage-demo.db
  • ../barcode-inventory/databases/*.db → ./data/reference/*.db

The real local files are only opened read-only; all prototype writes (stock
parity, demo lots) land inside ./data/. Then seeds a handful of demo lots
(expired / today / tomorrow / in-2-days, one thrown-away, one merged
shelf+backstock row, one note) so every status color is visible immediately.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
for _p in (str(HERE), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from suiteqt.upstream import repo_dir  # noqa: E402
from tracker_bridge import sd  # noqa: E402

SRC_STORE = repo_dir("spoilage") / "spoilage.db"
SRC_REF = repo_dir("inventory") / "databases"
DATA_DIR = REPO_ROOT / "data"


def backup_db(src: Path, dst: Path) -> None:
    """Consistent online copy of a SQLite DB (uses the backup API)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    src_con = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
    dst_con = sqlite3.connect(str(dst))
    try:
        with dst_con:
            src_con.backup(dst_con)
    finally:
        src_con.close()
        dst_con.close()


def seed_demo_lots(store_path: Path, ref_dir: Path) -> None:
    store = sd.SpoilageStore(store_path)
    try:
        if store.get_meta("pyside_proto_seeded"):
            return
        catalog = sd.ReferenceCatalog(ref_dir)
        today = date.today()
        existing_upcs = {r["upc"] for r in store.list_entries()}
        picks: list[tuple[dict, str]] = []
        for label in catalog.labels:
            for upc in catalog.by_label.get(label, []):
                product = catalog.lookup(upc)
                if product and product.get("title") and upc not in existing_upcs:
                    picks.append((product, label))
                if len(picks) >= 6:
                    break
            if len(picks) >= 6:
                break
        if len(picks) < 4:
            print(f"  ! catalogue has only {len(picks)} usable product(s); skipping demo seeding")
            store.set_meta("pyside_proto_seeded", "1")
            return

        # A: expired two days ago, 1 of 3 already thrown away
        a, a_label = picks[0]
        rec = store.add_entry(a["upc"], (today - timedelta(days=2)).isoformat(), 3,
                              a_label, today=today, location="shelf")
        store.update_entry(rec["id"], thrown_away=1)

        # B: expires today
        b, b_label = picks[1]
        store.add_entry(b["upc"], today.isoformat(), 4, b_label, today=today, location="shelf")

        # C: expires tomorrow — merged shelf + backstock lots + a worker note
        c, c_label = picks[2]
        c_exp = (today + timedelta(days=1)).isoformat()
        store.add_entry(c["upc"], c_exp, 5, c_label, today=today, location="shelf")
        store.add_entry(c["upc"], c_exp, 2, c_label, today=today, location="backstock")
        store.set_entry_note(c["upc"], c_exp, "Check date — rotate to front")

        # D: expires in 2 days, backstock only
        d, d_label = picks[3]
        store.add_entry(d["upc"], (today + timedelta(days=2)).isoformat(), 9,
                        d_label, today=today, location="backstock")
        store.set_meta("pyside_proto_seeded", "1")
        print(f"  seeded demo lots for {today.isoformat()}: A=expired-2d (1 thrown), "
              "B=today, C=tomorrow merged (note), D=in-2-days backstock")
    finally:
        store.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Copy local grocery data into ./data for the prototype")
    parser.add_argument("--no-seed", action="store_true", help="skip demo lot seeding")
    parser.add_argument("--source-store", default=str(SRC_STORE))
    parser.add_argument("--source-ref", default=str(SRC_REF))
    args = parser.parse_args()

    src_store = Path(args.source_store)
    src_ref = Path(args.source_ref)
    data_dir = DATA_DIR
    ref_dir = data_dir / "reference"
    store_path = data_dir / "spoilage-demo.db"

    if src_store.is_file():
        backup_db(src_store, store_path)
        print(f"copied store  {src_store} → {store_path}")
    else:
        print(f"  ! no local spoilage.db at {src_store}; creating empty demo store")
        sd.SpoilageStore(store_path).close()

    ref_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    if src_ref.is_dir():
        for db in sorted(src_ref.glob("*.db")):
            backup_db(db, ref_dir / db.name)
            copied += 1
        for extra in ("order.json", "categories.json"):
            src_extra = src_ref / extra
            if src_extra.is_file():
                shutil.copy2(src_extra, ref_dir / extra)
        print(f"copied {copied} reference database(s) → {ref_dir}")
    else:
        print(f"  ! no barcode-inventory databases at {src_ref}; reference catalog will be empty")

    if not copied:
        print("  ! reference dir is empty — expiry table will show unknown products")

    if not args.no_seed:
        seed_demo_lots(store_path, ref_dir)

    store = sd.SpoilageStore(store_path)
    try:
        s = store.stats(today=date.today(), days_ahead=sd.REPORT_DAYS)
        print(f"demo store ready: {store_path} — {s['entries']} entries, "
              f"{s['units']} units, {s['expired']} expired")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
