"""End-to-end cross-repo test: copos-bridge <-> copos-sim (clean-room simulator).

Skipped automatically when the sibling ``../copos-sim`` repository is absent.

Flow:
  1. copos-bridge exports local fixture DBs to ITMCAT/ITEMS/IPTMP files.
  2. The simulator (seeded with dirty demo data) imports those files.
  3. A sale and a PLU sale are rung in the simulator.
  4. The simulator exports items / movement / counts / TLOG files.
  5. copos-bridge classifies and re-imports every file, builds a match plan
     against the original catalog and compares counts.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SIM_DIR = os.path.abspath(os.path.join(HERE, "..", "copos-sim"))
SIM_CLI = os.path.join(SIM_DIR, "copos_sim_cli.py")
sys.path.insert(0, HERE)

import copos_formats as fmt
import normalize as nz
import translator as tr
from store import BridgeStore
from test_copos_bridge import (
    A_CODE, B_CODE, build_local_fixture, copos_row, make_products_db,
)


@unittest.skipUnless(os.path.isfile(SIM_CLI), "sibling copos-sim repo not present")
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-sim-integration-")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.mapping_path = os.path.join(self.tmp, "mapping.json")
        self.sim_db = os.path.join(self.tmp, "sim", "copos.db")
        os.makedirs(os.path.join(self.tmp, "sim"), exist_ok=True)
        self.sim_out = os.path.join(self.tmp, "sim-out")
        self.files_dir = os.path.join(self.tmp, "files")
        os.makedirs(self.files_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _sim(self, *args):
        proc = subprocess.run(
            [sys.executable, SIM_CLI, "--db", self.sim_db, *args],
            capture_output=True, text=True, timeout=120, cwd=SIM_DIR)
        return proc

    def test_export_import_sale_export_reimport_roundtrip(self):
        # 1. bridge export from local fixture
        bridge_out = os.path.join(self.tmp, "bridge-out")
        manifest = tr.export_files(self.bdir, self.mapping_path, bridge_out, prefix="001")
        self.assertEqual(manifest["summary"]["items"], 7)
        self.assertEqual(manifest["summary"]["categories"], 5)
        self.assertEqual(manifest["summary"]["pricing_rows"], 5)

        # 2. simulator init demo + import bridge files
        p = self._sim("init", "--demo", "--today", "2026-12-19")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("18 items", p.stdout)
        p = self._sim("import", os.path.join(bridge_out, "ITMCAT.TXT"),
                      os.path.join(bridge_out, "ITEMS001.TXT"),
                      os.path.join(bridge_out, "IPTMP001.TXT"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("categories imported", p.stdout)
        self.assertIn("items imported", p.stdout)
        self.assertIn("pricing imported", p.stdout)
        # 18 demo items + 7 local items; A_CODE (012000161), B_CODE
        # (400123456) and .1001 already exist in the demo data with the same
        # GTIN/PLU, so those 3 update and 4 are new (22 items total).
        self.assertIn("added=4", p.stdout)
        self.assertIn("updated=3", p.stdout)
        p = self._sim("summary")
        self.assertIn("Items: 22", p.stdout)
        # imported items exist with their local prices
        p = self._sim("show-item", A_CODE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Coca-Cola 12 Pack Cans 12 oz", p.stdout)
        self.assertIn("12 oz", p.stdout)

        # 3. sales on 2026-12-19: imported cola + demo PLU (weighted) + imported chip
        p = self._sim("sale", f"{A_CODE}:1", ".1001:0.5", "--date", "2026-12-19")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Sale #", p.stdout)
        self.assertIn("Coca-Cola 12 Pack Cans 12 oz", p.stdout)
        p = self._sim("sale", f"{B_CODE}:2", "--date", "2026-12-19", "--cashier", "AL")
        self.assertEqual(p.returncode, 0, p.stderr)
        # unknown code fails cleanly
        p = self._sim("sale", "000000000000", "--date", "2026-12-19")
        self.assertNotEqual(p.returncode, 0)

        # 4. simulator exports
        e_items = os.path.join(self.sim_out, "ITEMS900.TXT")
        e_cats = os.path.join(self.sim_out, "ITMCAT.TXT")
        e_mov = os.path.join(self.sim_out, "MOVEMENT.TXT")
        e_counts = os.path.join(self.sim_out, "IN202612.TXT")
        e_tlog = os.path.join(self.sim_out, "tx121926.txt")
        for kind, path, extra in (
            ("items", e_items, []),
            ("categories", e_cats, []),
            ("movement", e_mov, []),
            ("counts", e_counts, ["--month", "2026-12"]),
            ("tlog", e_tlog, ["--date", "2026-12-19"]),
        ):
            p = self._sim("export", kind, path, *extra)
            self.assertEqual(p.returncode, 0, f"{kind}: {p.stderr}\n{p.stdout}")
            self.assertTrue(os.path.isfile(path), kind)
        self.assertEqual(fmt.detect_kind(e_items), "items")
        self.assertEqual(fmt.detect_kind(e_cats), "categories")
        self.assertEqual(fmt.detect_kind(e_mov), "movement")
        self.assertEqual(fmt.detect_kind(e_counts), "counts")
        self.assertEqual(fmt.detect_kind(e_tlog), "tlog")
        # 3 sales on 12/19 (demo + cola + chip) and the demo return
        self.assertEqual(len(fmt.parse_tlog_file(e_tlog)), 4)
        self.assertEqual(len(fmt.parse_table_file(e_items, fmt.ITEM_COLUMNS)), 22)

        # 5. bridge re-imports simulator exports
        store = BridgeStore(os.path.join(self.tmp, "bridge.db"))
        try:
            res = tr.import_categories_file(e_cats, store)
            self.assertGreaterEqual(res["added"], 5)
            # item parse: 22 items, two canonical duplicates (12/13-digit pair)
            parsed_items = tr.parse_copos_items_file(e_items)
            self.assertEqual(len(parsed_items), 22)
            res = store.upsert_items(parsed_items, source_file="ITEMS900.TXT")
            self.assertEqual(res["added"], 22)
            res = tr.import_items_file(e_items, store)
            self.assertEqual(res["updated"], 22)

            res = tr.import_movement_file(e_mov, store)
            self.assertEqual(res["rows"], 22)
            mov = {r["item_code"]: dict(r) for r in store.movement()}
            # B_CODE sold 2 today inside 30d window
            self.assertGreaterEqual(mov[B_CODE]["sold_30d"], 2.0)
            # .1001 PLU sold 0.5 lb today
            self.assertGreaterEqual(mov[".1001"]["sold_30d"], 0.5)

            res = tr.import_counts_file(e_counts, store)
            self.assertEqual(res["count_month"], "2026-12")
            self.assertEqual(res["parsed"], 22)

            res = tr.import_tlog_file(e_tlog, store)
            s = res["summary"]
            self.assertEqual(s["sales_count"], 3)
            self.assertEqual(s["return_count"], 1)
            self.assertGreater(s["sales_total"], 0)
            self.assertLess(s["returns_total"], s["sales_total"])
            # seeded demo sale from earlier date is not in the 12/19 TLOG
            # but is captured by movement import.

            # build merge plan against the ORIGINAL local catalog
            catalog = tr.load_local_catalog(self.bdir)
            mapping = tr.MappingConfig(self.mapping_path)
            mapping.ensure_categories(catalog["categories"])
            staged = [dict(r) for r in store.items()]
            cats_by_code = {c["code"]: dict(c) for c in store.categories()}
            plan = tr.build_import_plan(staged, catalog, mapping, cats_by_code)
            c = plan["counts"]
            # all 7 canonical local items were present in the sim export
            self.assertEqual(c["matched"], 7)
            self.assertGreaterEqual(c["new"], 14)
            self.assertEqual(c["matched"] + c["new"], len(plan["entries"]))
            self.assertGreaterEqual(c["duplicate_copos"], 1)  # demo 12/13-digit pair
            b_entry = next(e for e in plan["entries"]
                           if e["canonical_key"] == nz.canonical_code(B_CODE))
            self.assertTrue(b_entry["local"]["db"] in ("Chips", "Dairy"))
            # B title changed by the sim's demo "MYSTERY CAN" import overwrite?
            # (sim import of B_CODE updated the demo row description to the bridge file's title)
            self.assertEqual(b_entry["copos"]["description"],
                             "Late July Sea Salt Tortilla Chips 8 oz")

            # counts comparison: all 7 local canonical items are present; the
            # demo 13-digit duplicate of local A adds one more matching count
            # row (8 matched rows, 14 unknown rows of 22).
            comp = tr.compare_counts(store, catalog, mapping, count_month="2026-12")
            self.assertEqual(comp["totals"]["matched"], 8)
            self.assertEqual(comp["totals"]["unknown"], 14)
            self.assertEqual(comp["count_month"], "2026-12")
            # .1001 quantity after the 0.5 lb sale? counts export reports QOH
            # (stock is not decremented by register_sale in the sim, only sales logs)
            oats = next(e for e in comp["entries"] if e["item_code"] == ".1001")
            self.assertEqual(oats["status"], "match")

            # re-import TLOG is idempotent
            res2 = tr.import_tlog_file(e_tlog, store)
            self.assertEqual(res2["summary"]["sales_count"], 3)
            n = store.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
            self.assertEqual(n, 4)

            # apply the re-imported plan into a fresh copy of the local fixture
            bdir2 = os.path.join(self.tmp, "databases-applied")
            build_local_fixture(bdir2)
            res = tr.apply_import_plan(plan, bdir2, target_label="copos-import",
                                       mapping=mapping, store=store)
            self.assertTrue(os.path.isfile(res["target_db"]))
            c2 = sqlite3.connect(os.path.join(bdir2, "chips.db"))
            c2.row_factory = sqlite3.Row
            row = c2.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone()
            # local brand filled from CoPOS brand code (if it was blank)
            self.assertIn(row["brand"], ("", "KOCO", "KO"))
            c2.close()
            # target database has all the demo/new items (>=14)
            c3 = sqlite3.connect(res["target_db"])
            n_new = c3.execute("SELECT COUNT(*) FROM products").fetchone()[0]
            self.assertGreaterEqual(n_new, 14)
            c3.close()
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
