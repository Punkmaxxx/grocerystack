#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for the PySide6 CoPOS simulator port.

Run from the pyside6-conversion repo root:

    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover \
        -s apps/copos_sim/tests -v

All databases are synthetic temp SQLite files (never local store data).
Write/register/item/category/inventory parity tests run the same operations on
the window and on a second direct ``CoPOSSim`` instance and compare results.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
import contextlib
import io

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
REPO_ROOT = APP_DIR.parent
for _p in (str(APP_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QPlainTextEdit, QPushButton
from unittest.mock import patch

import app as copos_app
from app import CoposMainWindow, ITEM_FORM_FIELDS
from copos_bridge import default_app_db_dir, simdb
from copos_models import (
    fmt_money,
    fmt_num,
    row_val,
    sort_cell_value,
    sort_rows_for,
    toggle_sort,
)
from copos_style import apply_copos_theme

APP = QApplication.instance() or QApplication([])
apply_copos_theme(APP)

CoPOSSim = simdb.CoPOSSim
make_gtin = simdb.make_gtin
TODAY = "2026-12-15"

# Synthetic product codes (private 999-prefix GTINs — not real store UPCs).
ALPHA = make_gtin("999000001")
BETA = make_gtin("999000002")
SALE_ITEM = make_gtin("999000003")
NO_PRICE = make_gtin("999000004")
BULK = ".1002"
MERGE_SRC = make_gtin("999000201")
MERGE_TGT = make_gtin("999000202")
DEL_ITEM = make_gtin("999000203")
APP_CHIPS = make_gtin("999000101")
APP_SECOND = make_gtin("999000102")
APP_MILK = make_gtin("999000103")


def item_data(code: str, desc: str, **overrides) -> dict:
    data = {
        "code": code, "description": desc, "category_code": "CAT1", "department": "1",
        "brand_code": "TS", "vendor_code": "V1", "item_units": "EA", "pack_size": "8 oz",
        "random_weight": "N", "food_item": "Y", "taxable": "N", "discountable": "Y",
        "ebt_eligible": "Y", "active": "Y", "qty_on_hand": "10", "reorder_level": "2",
        "location": "1a.1", "unit_cost": "1.00", "margin": "20", "unit_srp": "2.50",
        "receipt_desc": desc.upper()[:30],
    }
    data.update(overrides)
    return data


def seed_fixture(sim: CoPOSSim) -> None:
    sim.save_category({"code": "CAT1", "description": "Test Category", "food_item": "Y",
                       "random_weight": "N", "margin": "33"})
    sim.save_category({"code": "CAT2", "description": "Test Second", "food_item": "Y",
                       "random_weight": "N", "margin": "20"})
    sim.save_location("1a.1", "Aisle 1 Top Shelf", 2)
    sim.save_location("COOL1", "Walk-in Cooler", 4)
    items = [
        item_data(ALPHA, "Test Alpha", alt_code="ALT999001", qty_on_hand="10"),
        item_data(BETA, "Test Beta", category_code="CAT2", qty_on_hand="5",
                  unit_cost="1.50", unit_srp="3.00", margin="50", taxable="Y"),
        item_data(BULK, "Test Bulk Oats", brand_code="", pack_size="", item_units="LBS",
                  random_weight="Y", qty_on_hand="20", unit_cost="2.00", unit_srp="4.00",
                  margin="50", discountable="N", location="COOL1"),
        item_data(SALE_ITEM, "Test Sale Item", qty_on_hand="4", unit_cost="2.00",
                  unit_srp="5.00", margin="60", sale_price="4.00",
                  sale_starts="2026-12-01", sale_ends="2026-12-31"),
        item_data(NO_PRICE, "Test No Price", qty_on_hand="0", unit_cost="",
                  unit_srp=""),
    ]
    for data in items:
        sim.save_item(data)


def make_app_db_dir(parent: str) -> str:
    """Synthetic barcode-inventory shaped databases folder (3 products, 2 DBs)."""
    folder = os.path.join(parent, "appdb")
    os.makedirs(folder, exist_ok=True)
    columns = ["upc", "title", "brand", "manufacturer", "description", "category", "size",
               "srp", "cost", "lowest_price", "highest_price", "quantity_on_hand",
               "lookup_status", "lookup_sources", "created_at", "updated_at"]

    def add_db(filename: str, rows: list[dict]) -> None:
        conn = sqlite3.connect(os.path.join(folder, filename))
        conn.execute(
            """CREATE TABLE products (
                   upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
                   manufacturer TEXT DEFAULT '', description TEXT DEFAULT '',
                   category TEXT DEFAULT '', size TEXT DEFAULT '', srp REAL, cost REAL,
                   lowest_price REAL, highest_price REAL, quantity_on_hand INTEGER DEFAULT 0,
                   lookup_status TEXT DEFAULT 'found', lookup_sources TEXT DEFAULT '',
                   created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '')""")
        placeholders = ", ".join("?" * len(columns))
        for row in rows:
            values = []
            for col in columns:
                default = None if col in ("srp", "cost", "lowest_price", "highest_price",
                                          "quantity_on_hand") else ""
                values.append(row.get(col, default))
            conn.execute(f"INSERT INTO products({', '.join(columns)}) VALUES({placeholders})",
                         values)
        conn.commit()
        conn.close()

    add_db("chips.db", [
        {"upc": APP_CHIPS, "title": "App Test Chips", "brand": "AppBrand",
         "manufacturer": "AppBrand", "category": "Chips & Snacks", "size": "8 oz",
         "srp": 3.49, "cost": 1.25, "lowest_price": 3.49, "highest_price": 3.49,
         "quantity_on_hand": 4, "lookup_status": "found",
         "created_at": "2026-12-01T10:00:00Z"},
        {"upc": APP_SECOND, "title": "App Test Pretzels", "category": "Chips & Snacks",
         "size": "10 oz", "srp": 2.99, "cost": 1.00, "lowest_price": 2.99,
         "highest_price": 2.99, "quantity_on_hand": 1, "lookup_status": "found",
         "created_at": "2026-12-02T10:00:00Z"},
    ])
    add_db("dairy.db", [
        {"upc": APP_MILK, "title": "App Test Milk", "brand": "DairyBrand",
         "manufacturer": "DairyBrand", "category": "Dairy", "size": "1 gal",
         "lowest_price": None, "highest_price": 4.99, "quantity_on_hand": 2,
         "lookup_status": "found", "created_at": "2026-12-03T10:00:00Z"},
    ])
    return folder


def txn_rows(sim: CoPOSSim, txn_type: str = "S"):
    heads = [dict(r) for r in sim.conn.execute(
        "SELECT sale_date, txn_no, register_no, cashier, member_no, gross_sale, total_discount, "
        "total_sale, sales_tax, net_sale, items_count, cogs, gross_profit, void_flag, tender, "
        "sale_time, return_method FROM sales_headers WHERE txn_type=? "
        "ORDER BY sale_date, txn_no", (txn_type,)).fetchall()]
    lines = [dict(r) for r in sim.conn.execute(
        "SELECT sale_date, txn_no, line_no, item_code, qty, price_used, base_price, extension, "
        "sales_tax, cogs, gross_profit, discount, sale_indicator, department, category_code, "
        "units_of_sale FROM sales_lines WHERE txn_type=? ORDER BY sale_date, txn_no, line_no",
        (txn_type,)).fetchall()]
    return heads, lines


def escape(win: CoposMainWindow) -> None:
    win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                Qt.KeyboardModifier.NoModifier))


def label_texts(win: CoposMainWindow) -> list[str]:
    return [lbl.text() for lbl in win.content.findChildren(QLabel)]


class PortTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="copos-qt-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def path(self, name: str = "sim.db") -> str:
        return os.path.join(self.tmp, name)

    def make_window(self, name: str = "win.db", fixture: bool = True, seed_empty: bool = False,
                    confirm=None, **kwargs) -> CoposMainWindow:
        db_path = self.path(name)
        if fixture:
            seed = CoPOSSim(db_path)
            try:
                seed_fixture(seed)
            finally:
                seed.close()
        win = CoposMainWindow(
            db_path=db_path, today=kwargs.pop("today", TODAY), seed_empty=seed_empty,
            confirm_fn=confirm or (lambda _title, _text: True), **kwargs)
        self.addCleanup(win._on_close)
        return win

    def make_pair(self, extra=None, name: str = "win.db"):
        win = self.make_window(name, fixture=True)
        if extra is not None:
            extra(win.sim_db)
        direct_path = self.path("direct-" + name)
        direct = CoPOSSim(direct_path)
        self.addCleanup(direct.close)
        seed_fixture(direct)
        if extra is not None:
            extra(direct)
        return win, direct


class MenuNavigationTests(PortTestCase):
    def test_main_menu_render_header_prompt_and_buttons(self):
        win = self.make_window()
        self.assertEqual(win.screen, "main_menu")
        self.assertIn("CoPOS - Main Menu", win.header_center.text())
        self.assertIn("Type a menu path", win.status_text)
        self.assertEqual(len(win.menu_option_buttons), 13)
        self.assertEqual(win.menu_option_buttons[0][0], "1")
        self.assertTrue(win.menu_option_buttons[0][1].text().startswith("*1) Register"))
        self.assertEqual(win.menu_option_buttons[-1][0], "12")
        self.assertIn("items: 5", win.source_info.text())
        self.assertIn("win.db", win.source_info.text())
        self.assertEqual(win.src_btn_copos.objectName(), "barButtonSelected")
        self.assertEqual(win.src_btn_app.objectName(), "barButton")
        self.assertEqual(win.choice_buttons, [])
        # numeric prompt dispatches the same command paths
        win.menu_command_edit.setText("1")
        self.assertTrue(win._submit_menu_option())
        self.assertEqual(win.screen, "register")
        self.assertEqual(win.menu_command_edit.text(), "")
        # clicking a menu line navigates too
        win.show_main_menu()
        win.menu_option_buttons[3][1].click()
        self.assertEqual(win.screen, "database_menu")
        self.assertIn(">>> Database <<<", win.header_center.text())
        self.assertIn("[4]", win.header_left.text())

    def test_menu_command_dispatch_aliases_and_scope_pages(self):
        win = self.make_window()
        self.assertTrue(win.execute_menu_command("0"))  # alias -> 1.1 register
        self.assertEqual(win.screen, "register")
        win.show_main_menu()
        self.assertTrue(win.execute_menu_command("4.1"))
        self.assertEqual(win.screen, "items")
        win.show_main_menu()
        self.assertTrue(win.execute_menu_command("6.1.2"))
        self.assertEqual(win.screen, "inventory")
        win.show_main_menu()
        self.assertTrue(win.execute_menu_command("8.10.7"))
        self.assertEqual(win.screen, "reports")
        self.assertEqual(win._report_kind, "missing-cost")
        win.show_main_menu()
        self.assertTrue(win.execute_menu_command("10.9"))
        self.assertEqual(win.screen, "help")
        self.assertIn("Department list", " ".join(label_texts(win)))
        win.show_main_menu()
        self.assertFalse(win.execute_menu_command("bogus"))
        self.assertIn("Invalid option: bogus", win.status_text)
        self.assertFalse(win.execute_menu_command(""))
        for code, needle in (("2", "Receivables"), ("5", "Special Orders"), ("7", "Membership")):
            win.show_main_menu()
            self.assertTrue(win.execute_menu_command(code))
            self.assertEqual(win.screen, "help")
            self.assertIn(needle, " ".join(label_texts(win)))
            self.assertIn("informational page", win.status_text)
            self.assertTrue(win.go_back())
            self.assertEqual(win.screen, "main_menu")
        win.show_database_menu()
        self.assertTrue(win.execute_menu_command("4"))
        self.assertEqual(win.screen, "main_menu")

    def test_choice_bar_buttons_dispatch(self):
        win = self.make_window()
        win.show_items()
        bars = dict(win.choice_buttons)
        bars["Add"].click()
        self.assertEqual(win.screen, "item_editor")
        win.show_items()
        dict(win.choice_buttons)["Back"].click()
        self.assertEqual(win.screen, "database_menu")
        win.show_register()
        win.code_edit.setText(ALPHA)
        win.qty_edit.setText("1")
        dict(win.choice_buttons)["Ring Item"].click()
        self.assertEqual(len(win._cart), 1)
        self.assertEqual(win.sale_list.count(), 1)
        dict(win.choice_buttons)["Clear Sale"].click()
        self.assertEqual(win._cart, [])
        dict(win.choice_buttons)["Tender Cash"].click()
        self.assertIn("No items rung", win.status_text)

    def test_back_and_escape_navigation(self):
        win = self.make_window()
        self.assertFalse(win.go_back())
        self.assertIn("At Main Menu", win.status_text)
        win.show_items()
        escape(win)
        self.assertEqual(win.screen, "database_menu")
        win.show_register()
        escape(win)
        self.assertEqual(win.screen, "main_menu")
        win.show_system_menu()
        win.execute_menu_command("9.8.3")
        self.assertEqual(win.screen, "help")
        self.assertEqual(win._scope_back, win.show_system_menu)
        escape(win)
        self.assertEqual(win.screen, "system_menu")
        win.show_categories()
        win.show_category_editor("CAT1")
        escape(win)
        self.assertEqual(win.screen, "categories")
        escape(win)
        self.assertEqual(win.screen, "database_menu")


class RegisterTests(PortTestCase):
    def test_register_ring_preview_totals_override_and_errors(self):
        win = self.make_window()
        win.show_register()
        self.assertEqual(win.screen, "register")
        self.assertEqual([t for t, _b in win.choice_buttons],
                         ["Ring Item", "Tender Cash", "Tender Card", "Return Sale",
                          "Price Check", "Void Last", "Clear Sale", "BACK"])
        self.assertEqual(win.total_label.text(), "Total Sale: $0.00")
        # empty code
        self.assertIsNone(win.ring_item())
        self.assertIn("Scan or type an item code first", win.status_text)
        # invalid quantity / price override / unknown / no price
        win.code_edit.setText(ALPHA)
        win.qty_edit.setText("0")
        self.assertIsNone(win.ring_item())
        self.assertIn("Invalid quantity: 0", win.status_text)
        win.qty_edit.setText("1")
        win.price_edit.setText("abc")
        win.code_edit.setText(ALPHA)
        self.assertIsNone(win.ring_item())
        self.assertIn("Invalid price override: abc", win.status_text)
        win.price_edit.setText("")
        win.code_edit.setText("NOPE-1")
        self.assertIsNone(win.ring_item())
        self.assertIn("UNKNOWN OR INACTIVE ITEM: NOPE-1", win.status_text)
        win.code_edit.setText(NO_PRICE)
        self.assertIsNone(win.ring_item())
        self.assertIn("no sellable price", win.status_text)
        # ring alpha x2 (tap taxable) + beta x1 (taxable)
        win.price_edit.setText("")
        win.code_edit.setText(ALPHA)
        win.qty_edit.setText("2")
        line = win.ring_item()
        self.assertEqual(line["code"], ALPHA)
        self.assertEqual(line["qty"], 2.0)
        self.assertEqual(line["price"], 2.5)
        self.assertEqual(line["extension"], 5.0)
        self.assertIn("RANG: Test Alpha", win.status_text)
        self.assertEqual(win.sale_list.count(), 1)
        self.assertEqual(win.qty_edit.text(), "1")
        self.assertEqual(win.gross_label.text(), "Gross: $5.00")
        self.assertEqual(win.total_label.text(), "Total Sale: $5.00")
        self.assertEqual(win.tax_label.text(), "Tax: $0.00")
        # alt / scan code lookup
        win.code_edit.setText("ALT999001")
        win.qty_edit.setText("1")
        self.assertEqual(win.ring_item()["code"], ALPHA)
        self.assertEqual(win.sale_list.count(), 2)
        self.assertEqual(win.total_label.text(), "Total Sale: $7.50")
        # member discount applies to discountable Y items (both alpha lines) and tax on beta
        win.member_edit.setText("1001")
        win.code_edit.setText(BETA)
        win.qty_edit.setText("1")
        win.ring_item()
        self.assertEqual(win.sale_list.count(), 3)
        # gross 2.50 + 2.50 + 3.00 = 10.50; discount 10% on 7.50 + 3.00 = 1.05
        # tax 7% on taxed (3.00 - 0.30) = 0.189 -> 0.19
        self.assertEqual(win.gross_label.text(), "Gross: $10.50")
        self.assertEqual(win.discount_label.text(), "Discounts: $1.05")
        self.assertEqual(win.tax_label.text(), "Tax: $0.19")
        self.assertEqual(win.total_label.text(), "Total Sale: $9.64")
        # clear sale
        win.clear_sale()
        self.assertEqual(win.sale_list.count(), 0)
        self.assertEqual(win.gross_label.text(), "Gross: $0.00")
        self.assertEqual(win._cart, [])
        # price override + weighted bulk quantity
        win.member_edit.setText("")
        win.code_edit.setText(ALPHA)
        win.qty_edit.setText("1")
        win.price_edit.setText("1.50")
        override_line = win.ring_item()
        self.assertEqual(override_line["price"], 1.5)
        self.assertEqual(override_line["extension"], 1.5)
        self.assertNotIn("SALE", win.sale_list.item(0).text())
        win.code_edit.setText(BULK)
        win.qty_edit.setText("0.5")
        win.price_edit.setText("")
        bulk_line = win.ring_item()
        self.assertEqual(bulk_line["code"], BULK)
        self.assertEqual(bulk_line["qty"], 0.5)
        self.assertEqual(bulk_line["extension"], 2.0)
        self.assertEqual(win.sale_list.count(), 2)

    def test_register_sale_price_window_and_tender_parity(self):
        win, direct = self.make_pair()
        win.show_register()
        self.assertEqual(win.ring_item(SALE_ITEM, "1")["price"], 4.0)
        self.assertIn("SALE", win.sale_list.item(0).text())
        win.ring_item(ALPHA, "2")
        win.cashier_edit.setText("TST")
        win.member_edit.setText("1001")
        win.tender_sale("card")
        self.assertEqual(win._cart, [])
        self.assertEqual(win.sale_list.count(), 0)
        self.assertIn("*** SALE #1 COMPLETE ***", win.receipt_label.text())
        self.assertIn("CARD", win.receipt_label.text())
        self.assertEqual(win._last_receipt, win.receipt_label.text())
        self.assertEqual(win.status_text, win._last_receipt)
        # direct CoPOSSim call with the same cart
        direct_res = direct.register_sale(
            [{"code": SALE_ITEM, "qty": 1}, {"code": ALPHA, "qty": 2}],
            cashier="TST", member_no="1001", tender="card", sale_date=TODAY)
        res = direct.conn.execute("SELECT * FROM sales_headers WHERE txn_type='S'").fetchone()
        self.assertEqual(res["total_sale"], direct_res["total_sale"])
        win_heads, win_lines = txn_rows(win.sim_db)
        dir_heads, dir_lines = txn_rows(direct)
        self.assertEqual(win_heads, dir_heads)
        self.assertEqual(win_lines, dir_lines)
        self.assertEqual(win_heads[0]["total_sale"], direct_res["total_sale"])
        self.assertEqual(len(win_lines), 2)
        self.assertEqual({ln["sale_indicator"] for ln in win_lines}, {"Y", ""})
        # receipt number matches upstream result
        self.assertEqual(win_heads[0]["txn_no"], 1)
        # empty tender / return guards
        win.show_register()
        self.assertIsNone(win.tender_sale("cash"))
        self.assertIn("No items rung", win.status_text)
        self.assertIsNone(win.tender_return())
        self.assertIn("No items rung", win.status_text)

    def test_register_price_override_parity_and_sale_date_override(self):
        win, direct = self.make_pair()
        win.show_register()
        win.ring_item(ALPHA, "1", price="1.00")
        win.tender_sale("cash")
        direct.register_sale([{"code": ALPHA, "qty": 1, "price": 1.0}],
                             cashier="BR", member_no="", tender="cash", sale_date=TODAY)
        self.assertEqual(txn_rows(win.sim_db, "S"), txn_rows(direct, "S"))
        heads, lines = txn_rows(win.sim_db, "S")
        self.assertAlmostEqual(heads[0]["gross_sale"], 1.0)
        self.assertAlmostEqual(heads[0]["total_sale"], 1.0)
        self.assertAlmostEqual(heads[0]["sales_tax"], 0.0)
        self.assertEqual(lines[0]["base_price"], 2.5)
        self.assertEqual(lines[0]["price_used"], 1.0)
        # outside the sale window the SRP applies (--today changes the sale date)
        other = self.make_window("outside.db", today="2027-02-01")
        other.show_register()
        self.assertEqual(other.ring_item(SALE_ITEM, "1")["price"], 5.0)
        self.assertNotIn("SALE", other.sale_list.item(0).text())

    def test_register_return_void_and_clear_parity(self):
        win, direct = self.make_pair()
        win.show_register()
        win.ring_item(ALPHA, "1")
        self.assertIsNotNone(win.tender_return())
        direct.register_return([{"code": ALPHA, "qty": 1}], cashier="BR",
                               return_date=TODAY, method=4)
        self.assertEqual(txn_rows(win.sim_db, "R"), txn_rows(direct, "R"))
        self.assertIn("*** RETURN #1 COMPLETE ***", win.receipt_label.text())
        self.assertIn("gross=$2.50", win.receipt_label.text())
        # sale then void
        win.ring_item(BETA, "1")
        sale = win.tender_sale("cash")
        self.assertEqual(sale["sale_no"], 1)
        direct.register_sale([{"code": BETA, "qty": 1}], cashier="BR",
                             tender="cash", sale_date=TODAY)
        voided = win.void_last()
        self.assertEqual(voided["txn_no"], 1)
        self.assertEqual(voided["sale_date"], TODAY)
        self.assertIn("flagged void (1.2)", win.status_text)
        direct_void = direct.void_sale(sale_date=TODAY)
        self.assertEqual(voided, direct_void)
        self.assertEqual(txn_rows(win.sim_db, "S"), txn_rows(direct, "S"))
        self.assertEqual(txn_rows(win.sim_db, "S")[0][0]["void_flag"], "Y")
        # void on a date with no sale fails cleanly
        empty = self.make_window("void-empty.db", today="2026-01-02")
        empty.show_register()
        self.assertIsNone(empty.void_last())
        self.assertIn("*** VOID FAILED", empty.status_text)
        # clear sale resets the cart
        win.ring_item(ALPHA, "3")
        self.assertEqual(win.sale_list.count(), 1)
        win.clear_sale()
        self.assertEqual(win._cart, [])
        self.assertEqual(win.sale_list.count(), 0)
        self.assertEqual(win.status_text, "Sale cleared.")

    def test_register_price_check(self):
        win = self.make_window()
        win.show_register()
        self.assertIsNone(win.price_check())
        self.assertIn("enter an item code first", win.status_text)
        win.code_edit.setText("NOPE-77")
        self.assertIsNone(win.price_check())
        self.assertIn("not found or inactive", win.status_text)
        win.code_edit.setText(ALPHA)
        pc = win.price_check()
        self.assertEqual(pc["price"], 2.5)
        self.assertFalse(pc["sale"])
        self.assertIn("SRP=$2.50", pc["text"])
        self.assertIn("effective=$2.50", pc["text"])
        self.assertIn("cat=CAT1", pc["text"])
        self.assertEqual(win.receipt_label.text(), pc["text"])
        win.code_edit.setText(SALE_ITEM)
        sale_pc = win.price_check()
        self.assertTrue(sale_pc["sale"])
        self.assertEqual(sale_pc["price"], 4.0)
        self.assertIn("(SALE)", sale_pc["text"])
        alt_pc = win.price_check("ALT999001")
        self.assertEqual(row_val(alt_pc["item"], "code"), ALPHA)


class SourceSwitchTests(PortTestCase):
    def test_source_switch_app_readonly_everywhere(self):
        app_dir = make_app_db_dir(self.tmp)
        win = self.make_window(app_db_dir=app_dir)
        win.show_items()
        self.assertEqual(len(win.refresh_items()), 5)
        self.assertTrue(win.switch_source("app"))
        self.assertEqual(win.source_mode, "app")
        self.assertTrue(win.is_readonly())
        self.assertIs(win.db, win.app_source)
        self.assertEqual(win.screen, "items")  # current screen re-rendered in app mode
        self.assertIn("APP DATABASE (READ-ONLY)", win.source_info.text())
        self.assertIn("READ-ONLY", win.status_text)
        self.assertEqual(win.src_btn_app.objectName(), "barButtonSelected")
        self.assertEqual(win.src_btn_copos.objectName(), "barButton")
        rows = win.refresh_items("")
        self.assertEqual(len(rows), 3)
        self.assertEqual(win.items_model.rowCount(), 3)
        milk_rows = win.refresh_items("milk")
        self.assertEqual(len(milk_rows), 1)
        self.assertEqual(milk_rows[0]["code"], APP_MILK)
        self.assertEqual(milk_rows[0]["unit_srp"], 4.99)
        win.refresh_items("")
        model_row = win.items_model.row_at(win.items_model.index_of_key(APP_CHIPS))
        self.assertEqual(row_val(model_row, "source_db"), "Chips")
        self.assertIn("3 item(s) found / 3 total", win.items_count_label.text())
        # item editor shows app data but Save is refused
        win.show_item_editor(APP_CHIPS)
        self.assertEqual(win.item_edits["description"].text(), "App Test Chips")
        self.assertEqual(win.item_edits["unit_srp"].text(), "3.49")
        self.assertIsNone(win.save_item_form())
        self.assertIn("READ-ONLY", win.status_text)
        win.show_merge_items(APP_CHIPS, APP_MILK)
        self.assertIsNone(win.merge_item_form())
        self.assertIn("READ-ONLY", win.status_text)
        # categories / inventory / locations in app mode
        win.show_categories()
        self.assertEqual(len(win.refresh_categories()), 2)
        win.show_category_editor()
        self.assertIsNone(win.save_category_form())
        self.assertIn("READ-ONLY", win.status_text)
        win.show_inventory()
        self.assertEqual(len(win.refresh_inventory()), 3)
        win.count_code_edit.setText(APP_CHIPS)
        win.count_qty_edit.setText("3")
        self.assertIsNone(win.save_count_entry())
        self.assertIn("READ-ONLY", win.status_text)
        win.show_locations()
        self.assertEqual(len(win.refresh_locations()), 0)
        win.loc_code_edit.setText("A1")
        self.assertIsNone(win.save_location_form())
        self.assertIn("READ-ONLY", win.status_text)
        win.show_register()
        self.assertEqual(win.screen, "register")
        self.assertIsNone(win.ring_item(APP_CHIPS, "1"))
        self.assertIn("READ-ONLY", win.status_text)
        self.assertIsNone(win.tender_sale("cash"))
        # price check works read-only
        pc = win.price_check(APP_CHIPS)
        self.assertEqual(pc["price"], 3.49)
        # pricing / constants / backup / import refused
        win.show_price_editor()
        self.assertIsNotNone(win.load_price_item(APP_CHIPS))
        self.assertIsNone(win.save_price_form())
        self.assertIn("READ-ONLY", win.status_text)
        win.show_constants()
        self.assertIsNone(win.save_constants_form())
        self.assertIn("READ-ONLY", win.status_text)
        self.assertIsNone(win.backup_database(self.path("x.db")))
        self.assertIn("READ-ONLY", win.status_text)
        win.show_import()
        imp = win.do_import_file(self.path("whatever.txt"))
        self.assertIn("read-only", imp["error"])
        # exports work from app source; TLOG explains it is unavailable
        win.show_export()
        out = self.path("app-items.TXT")
        res = win.do_export("items", out)
        self.assertEqual(res["kind"], "items")
        self.assertTrue(os.path.isfile(out))
        self.assertIn("=== EXPORTED items:", win.export_log.toPlainText())
        err = win.do_export("tlog", self.path("tx.txt"))
        self.assertIn("error", err)
        self.assertIn("not available", err["error"])
        # reports adapt to app source
        win.show_reports("valuation")
        val = win.generate_report("valuation")
        self.assertIn("APP DATABASE VIEW", val)
        self.assertIn("APP DATABASE VIEW", win.report_text.toPlainText())
        win.show_reports("recap")
        self.assertIn("No sales transactions", win.report_text.toPlainText())
        # switch back to CoPOS database
        self.assertTrue(win.switch_source("copos"))
        self.assertEqual(win.source_mode, "copos")
        self.assertFalse(win.is_readonly())
        win.show_items()
        self.assertEqual(len(win.refresh_items()), 5)
        win.show_register()
        self.assertIsNotNone(win.ring_item(ALPHA, "1"))
        # missing app dir refused cleanly, keeps CoPOS mode
        bad = self.make_window("bad.db", app_db_dir=self.path("missing-dir"))
        self.assertFalse(bad.switch_source("app"))
        self.assertEqual(bad.source_mode, "copos")
        self.assertIn("APP DATABASE UNAVAILABLE", bad.status_text)

    def test_start_in_app_source(self):
        app_dir = make_app_db_dir(self.tmp)
        win = self.make_window("startapp.db", app_db_dir=app_dir, source="app")
        self.assertEqual(win.source_mode, "app")
        self.assertTrue(win.is_readonly())
        self.assertEqual(win.screen, "main_menu")
        self.assertIn("APP DATABASE (READ-ONLY)", win.source_info.text())
        self.assertEqual(len(win.refresh_items()), 3)


class ItemTests(PortTestCase):
    def test_item_list_search_sort_and_heading_toggle(self):
        win = self.make_window()
        win.show_items()
        rows = win.refresh_items()
        self.assertEqual(len(rows), 5)
        self.assertEqual(win.items_model.rowCount(), 5)
        self.assertIn("5 item(s) found / 5 total", win.items_count_label.text())
        # search (case-insensitive; description/category/brand fields)
        self.assertEqual([r["code"] for r in win.refresh_items("beta")], [BETA])
        self.assertEqual([r["code"] for r in win.refresh_items("CAT2")], [BETA])
        self.assertEqual(win.refresh_items("nothing-matches"), [])
        self.assertEqual(win.items_model.rowCount(), 0)
        win.search_edit.setText("")
        self.assertEqual(len(win.refresh_items()), 5)
        # description sort asc/desc; model order follows
        win._sort_items_by_heading("description")
        self.assertEqual(win._sort_states["items"], {"col": "description", "desc": False})
        rows = win.refresh_items()
        descs = [row_val(r, "description") for r in rows]
        self.assertEqual(descs, sorted(descs, key=str.casefold))
        self.assertEqual(win.items_model.row_at(0)["description"], descs[0])
        win._sort_items_by_heading("description")
        self.assertTrue(win._sort_states["items"]["desc"])
        rows = win.refresh_items()
        descs = [row_val(r, "description") for r in rows]
        self.assertEqual(descs[0], sorted(descs, key=str.casefold)[-1])
        # numeric cost sort: blanks last in both directions
        win._sort_items_by_heading("cost")
        rows = win.refresh_items()
        costs = [row_val(r, "unit_cost") for r in rows]
        self.assertEqual(costs[:4], [1.0, 1.5, 2.0, 2.0])
        self.assertIsNone(costs[-1])
        win._sort_items_by_heading("cost")
        rows = win.refresh_items()
        costs = [row_val(r, "unit_cost") for r in rows]
        self.assertEqual(costs[:4], [2.0, 2.0, 1.5, 1.0])
        self.assertIsNone(costs[-1])
        # header click uses the same toggle
        win._on_items_header_clicked(1)  # description column
        self.assertEqual(win._sort_states["items"]["col"], "description")
        self.assertFalse(win._sort_states["items"]["desc"])
        # real header signal -> column key lookup
        win._sort_states["items"] = {"col": None, "desc": False}
        win.refresh_items()
        win.items_table.horizontalHeader().sectionClicked.emit(1)
        self.assertEqual(win._sort_states["items"], {"col": "description", "desc": False})
        records = win.items_model.rows
        self.assertEqual(len(records), 5)

    def test_item_editor_create_update_plu_and_errors(self):
        win = self.make_window()
        win.show_items()
        win.show_item_editor()
        self.assertEqual(win.screen, "item_editor")
        self.assertIn(">>> Item Add / Edit <<<", win.header_center.text())
        self.assertIsNone(win._item_editor_code)
        self.assertEqual(len(win.item_edits), len(ITEM_FORM_FIELDS))
        self.assertEqual(win.item_edits["department"].text(), "1")
        self.assertEqual(win.item_edits["item_units"].text(), "EA")
        self.assertEqual(win.item_edits["food_item"].text(), "Y")
        self.assertEqual(win.item_edits["active"].text(), "Y")
        self.assertEqual(win.item_edits["qty_on_hand"].text(), "0")
        new_code = make_gtin("999000555")
        win.item_edits["code"].setText(new_code)
        win.item_edits["description"].setText("Test New Item")
        win.item_edits["category_code"].setText("CAT1")
        win.item_edits["unit_cost"].setText("1.20")
        win.item_edits["margin"].setText("40")
        win.item_edits["unit_srp"].setText("2.00")
        win.item_edits["taxable"].setText("Y")
        win.item_edits["qty_on_hand"].setText("7")
        win.item_edits["pack_size"].setText("12 oz")
        res = win.save_item_form()
        self.assertEqual(res["action"], "added")
        self.assertEqual(res["code"], new_code)
        self.assertEqual(win.screen, "items")
        item = win.db.get_item(new_code)
        self.assertIsNotNone(item)
        self.assertEqual(item["description"], "Test New Item")
        self.assertEqual(item["unit_srp"], 2.0)
        self.assertEqual(item["qty_on_hand"], 7.0)
        self.assertEqual(item["taxable"], "Y")
        self.assertIsNotNone(item["item_int"])
        self.assertEqual(len(win.refresh_items()), 6)
        # edit an existing item (fields prefilled, numeric formatted, dates US style)
        win.show_item_editor(ALPHA)
        self.assertEqual(win._item_editor_code, ALPHA)
        self.assertEqual(win.item_edits["description"].text(), "Test Alpha")
        self.assertEqual(win.item_edits["unit_cost"].text(), "1.00")
        self.assertEqual(win.item_edits["unit_srp"].text(), "2.50")
        win.item_edits["description"].setText("Test Alpha Edited")
        win.item_edits["unit_srp"].setText("2.75")
        res = win.save_item_form()
        self.assertEqual(res["action"], "updated")
        self.assertEqual(win.db.get_item(ALPHA)["description"], "Test Alpha Edited")
        self.assertEqual(win.db.get_item(ALPHA)["unit_srp"], 2.75)
        # validation / missing item
        win.show_item_editor()
        win.item_edits["code"].setText(make_gtin("999000557"))
        win.item_edits["description"].setText("")
        self.assertIsNone(win.save_item_form())
        self.assertIn("ITEM SAVE FAILED", win.status_text)
        self.assertIsNone(win.db.get_item(make_gtin("999000557")))
        win.show_item_editor("DOES-NOT-EXIST")
        self.assertEqual(win.screen, "items")
        self.assertEqual(win.items_model.rowCount(), win.db.item_count())
        self.assertEqual(win.items_model.rowCount(), 6)
        # .PLU helper resolves the next free 4-digit PLU
        win.show_item_editor()
        win.item_edits["code"].setText(".PLU")
        win.item_edits["description"].setText("Test PLU Item")
        win.item_edits["unit_srp"].setText("1.50")
        res = win.save_item_form()
        self.assertEqual(res["code"], "1001")
        self.assertIsNotNone(win.db.get_item("1001"))
        # save & continue keeps the form open for the next item
        win.show_item_editor()
        win.item_edits["code"].setText(make_gtin("999000558"))
        win.item_edits["description"].setText("Test Continue Item")
        win.item_edits["unit_srp"].setText("3.25")
        res = win.save_item_form(continue_new=True)
        self.assertEqual(res["action"], "added")
        self.assertEqual(win.screen, "item_editor")
        self.assertIsNone(win._item_editor_code)
        self.assertEqual(win.item_edits["code"].text(), "")
        self.assertIn("Enter the next item", win.status_text)

    def test_item_delete_and_merge_parity(self):
        def extra(sim):
            sim.save_item(item_data(MERGE_SRC, "Test Merge Source"))
            sim.save_item(item_data(MERGE_TGT, "Test Merge Target"))
            sim.save_item(item_data(DEL_ITEM, "Test Delete Me"))
            sim.register_sale([{"code": MERGE_SRC, "qty": 1}], sale_date=TODAY)

        win, direct = self.make_pair(extra)
        win.show_items()
        win.show_merge_items(MERGE_SRC, MERGE_TGT)
        self.assertEqual(win.merge_source_edit.text(), MERGE_SRC)
        self.assertEqual(win.merge_target_edit.text(), MERGE_TGT)
        win_res = win.merge_item_form()
        direct_res = direct.merge_items(MERGE_SRC, MERGE_TGT)
        self.assertEqual(win_res, direct_res)
        self.assertEqual(win_res["sales_lines_moved"], 1)
        self.assertEqual(win.screen, "items")
        self.assertIn("Merged", win.status_text)
        self.assertIsNone(win.db.get_item(MERGE_SRC))
        self.assertIsNone(direct.get_item(MERGE_SRC))
        self.assertIsNotNone(win.db.get_item(MERGE_TGT))
        self.assertEqual(txn_rows(win.sim_db, "S"), txn_rows(direct, "S"))
        self.assertIn("sales line(s) moved", win.status_text)
        # merge errors
        win.show_merge_items("MISSING-CODE", MERGE_TGT)
        self.assertIsNone(win.merge_item_form())
        self.assertIn("*** MERGE FAILED", win.status_text)
        # delete: confirm=True uses the injected confirm callback
        self.assertTrue(win.delete_item_code(DEL_ITEM, confirm=True))
        self.assertTrue(direct.delete_item(DEL_ITEM))
        self.assertIsNone(win.db.get_item(DEL_ITEM))
        self.assertIn("Deleted item", win.status_text)
        # confirm refused -> nothing deleted
        refused = self.make_window("refused.db", confirm=lambda _t, _x: False)
        refused.show_items()
        refused_idx = refused.items_model.index_of_key(ALPHA)
        refused.items_table.selectRow(refused_idx)
        refused._delete_selected_item()
        self.assertIsNotNone(refused.db.get_item(ALPHA))
        self.assertEqual(refused._selected_item_code(), ALPHA)
        # item with sales history cannot be deleted (upstream error surfaced)
        self.assertFalse(win.delete_item_code(MERGE_TGT, confirm=False))
        self.assertIn("*** DELETE FAILED", win.status_text)
        self.assertIn("sales history", win.status_text)
        # selected-row delete with confirm
        win.show_items()
        sel_idx = win.items_model.index_of_key(MERGE_TGT)  # still exists
        win.items_table.selectRow(sel_idx)
        self.assertEqual(win._selected_item_code(), MERGE_TGT)
        win._edit_selected_item()
        self.assertEqual(win.screen, "item_editor")
        self.assertEqual(win._item_editor_code, MERGE_TGT)


class CategoryTests(PortTestCase):
    def test_category_screen_crud_merge_parity_and_sorting(self):
        def extra(sim):
            sim.save_category({"code": "CAT3", "description": "Unused Category", "food_item": "Y",
                               "random_weight": "N", "margin": "15"})

        win, direct = self.make_pair(extra)
        win.show_categories()
        self.assertEqual(win.screen, "categories")
        self.assertEqual(len(win.refresh_categories()), 3)
        self.assertEqual(win.cats_model.rowCount(), 3)
        # sorting by margin (numeric)
        win._sort_categories_by_heading("margin")
        rows = win.refresh_categories()
        self.assertEqual([r["code"] for r in rows], ["CAT3", "CAT2", "CAT1"])
        win._sort_categories_by_heading("margin")
        rows = win.refresh_categories()
        self.assertEqual([r["code"] for r in rows], ["CAT1", "CAT2", "CAT3"])
        # create
        win.show_category_editor()
        self.assertEqual(win.category_edits["food_item"].text(), "Y")
        self.assertEqual(win.category_edits["random_weight"].text(), "N")
        self.assertEqual(win.category_edits["margin"].text(), "33")
        data = {"code": "NEWCAT", "description": "Test New Cat", "food_item": "Y",
                "random_weight": "N", "margin": "25"}
        for key, value in data.items():
            win.category_edits[key].setText(value)
        win_res = win.save_category_form()
        direct_res = direct.save_category(dict(data), original_code=None)
        self.assertEqual(win_res["action"], "added")
        self.assertEqual(win_res["code"], direct_res["code"])
        self.assertEqual(direct_res["action"], "added")
        self.assertEqual(win.screen, "categories")
        self.assertEqual(len(win.refresh_categories()), 4)
        # edit (rename description) with selected-row helper
        win.cats_table.selectRow(win.cats_model.index_of_key("CAT3"))
        self.assertEqual(win._selected_category_code(), "CAT3")
        win._edit_selected_category()
        self.assertEqual(win.screen, "category_editor")
        self.assertEqual(win._category_editor_code, "CAT3")
        self.assertEqual(win.category_edits["description"].text(), "Unused Category")
        win.category_edits["description"].setText("Test Renamed Cat")
        win.category_edits["margin"].setText("18")
        win_res = win.save_category_form()
        edit_data = {"code": "CAT3", "description": "Test Renamed Cat", "food_item": "Y",
                     "random_weight": "N", "margin": "18"}
        direct_res = direct.save_category(dict(edit_data), original_code="CAT3")
        self.assertEqual(win_res["action"], "updated")
        self.assertEqual(win_res["category"]["description"], direct_res["category"]["description"])
        self.assertEqual(win_res["category"]["margin"], 18.0)
        self.assertIn("Category updated: CAT3", win.status_text)
        # merge CAT2 into CAT1 moves the BETA item
        win.show_merge_categories("CAT2", "CAT1")
        win_res = win.merge_category_form()
        direct_res = direct.merge_categories("CAT2", "CAT1")
        self.assertEqual(win_res, direct_res)
        self.assertEqual(win_res["items_moved"], 1)
        self.assertEqual(win.db.get_item(BETA)["category_code"], "CAT1")
        self.assertNotIn("CAT2", [r["code"] for r in win.db.list_categories()])
        # delete category in use is refused; unused category deletes
        self.assertFalse(win.delete_category_code("CAT1", confirm=False))
        self.assertIn("CATEGORY DELETE FAILED", win.status_text)
        self.assertTrue(win.delete_category_code("NEWCAT", confirm=False))
        self.assertTrue(direct.delete_category("NEWCAT"))
        self.assertNotIn("NEWCAT", [r["code"] for r in win.db.list_categories()])
        self.assertEqual(win.screen, "categories")
        # validation error path
        win.show_category_editor()
        win.category_edits["code"].setText("")
        win.category_edits["description"].setText("No Code")
        self.assertIsNone(win.save_category_form())
        self.assertIn("CATEGORY SAVE FAILED", win.status_text)
        win.show_category_editor("NOPE-CAT")
        self.assertEqual(win.screen, "categories")
        self.assertIn("4.2 Item Category Database", win.status_text)


class InventoryTests(PortTestCase):
    def test_inventory_counts_sort_and_export_parity(self):
        win, direct = self.make_pair()
        win.show_inventory()
        self.assertEqual(win.screen, "inventory")
        self.assertIn(">>> Periodic Inventory Figures <<<", win.header_center.text())
        self.assertIn("Items: 5", win.inv_summary_label.text())
        self.assertIn("Count snapshot rows: 0", win.inv_summary_label.text())
        self.assertEqual(len(win.refresh_inventory()), 5)
        self.assertEqual(win.inv_model.rowCount(), 5)
        # invalid entries
        self.assertIsNone(win.save_count_entry())
        self.assertIn("Enter Item Code and Qty Counted first", win.status_text)
        win.count_code_edit.setText(ALPHA)
        win.count_qty_edit.setText("abc")
        self.assertIsNone(win.save_count_entry())
        self.assertIn("COUNT FAILED", win.status_text)
        win.count_qty_edit.setText("3")
        win.count_month_edit.setText("2026-12")
        res = win.save_count_entry()
        self.assertEqual(res, {"code": ALPHA, "description": "Test Alpha", "qty": 3.0,
                               "month": "2026-12"})
        direct_res = direct.record_count(ALPHA, "3", month="2026-12")
        self.assertEqual(res, direct_res)
        self.assertEqual(win.db.get_item(ALPHA)["qty_on_hand"], 3.0)
        self.assertEqual(direct.get_item(ALPHA)["qty_on_hand"], 3.0)
        self.assertIn("Counted", win.count_info_label.text())
        self.assertIn("-> Qty 3 (2026-12)", win.count_info_label.text())
        self.assertIn("Count saved: Test Alpha", win.status_text)
        self.assertEqual(win.count_code_edit.text(), "")
        self.assertEqual(win.count_qty_edit.text(), "")
        win_counts = [dict(r) for r in win.sim_db.conn.execute(
            "SELECT count_month, code, qty, description FROM counts ORDER BY count_month, code")]
        dir_counts = [dict(r) for r in direct.conn.execute(
            "SELECT count_month, code, qty, description FROM counts ORDER BY count_month, code")]
        self.assertEqual(win_counts, dir_counts)
        # numeric qty sorting + red-zero foreground rule
        win._sort_inventory_by_heading("qty")
        rows = win.refresh_inventory()
        qtys = [r["qty_on_hand"] for r in rows]
        self.assertEqual(qtys, [0.0, 3.0, 4.0, 5.0, 20.0])
        self.assertEqual(win.inv_model.row_at(0)["code"], NO_PRICE)
        win._sort_inventory_by_heading("qty")
        rows = win.refresh_inventory()
        self.assertEqual([r["qty_on_hand"] for r in rows], [20.0, 5.0, 4.0, 3.0, 0.0])
        # counts export (writes a real file in the temp dir)
        out = self.path("IN202612.TXT")
        res = win.do_export("counts", out, month="2026-12")
        self.assertEqual(res["kind"], "counts")
        self.assertEqual(res["chars"], len(win.db.export_counts_text("2026-12")))
        self.assertTrue(os.path.isfile(out))
        with open(out, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), win.counts_text("2026-12"))
        self.assertEqual(win.default_export_name("counts", "2026-12"), "IN202612.TXT")


class LocationTests(PortTestCase):
    def test_locations_save_sort_delete_parity(self):
        win, direct = self.make_pair()
        win.show_locations()
        self.assertEqual(win.screen, "locations")
        self.assertEqual(len(win.refresh_locations()), 2)
        self.assertEqual(win.locations_model.rowCount(), 2)
        win.loc_code_edit.setText("LOC9")
        win.loc_desc_edit.setText("Test Aisle 9")
        win.loc_feet_edit.setText("6.5")
        res = win.save_location_form()
        direct_res = direct.save_location("LOC9", "Test Aisle 9", "6.5")
        self.assertEqual(res, direct_res)
        self.assertEqual(res["code"], "LOC9")
        self.assertEqual(res["linear_feet"], 6.5)
        self.assertEqual(len(win.refresh_locations()), 3)
        self.assertEqual(win.loc_code_edit.text(), "")
        self.assertIn("Saved location LOC9", win.status_text)
        # sort numeric linear feet
        win._sort_locations_by_heading("feet")
        rows = win.refresh_locations()
        self.assertEqual([r["location_code"] for r in rows], ["1a.1", "COOL1", "LOC9"])
        win._sort_locations_by_heading("feet")
        rows = win.refresh_locations()
        self.assertEqual(rows[0]["location_code"], "LOC9")
        # delete selected row
        win._sort_locations_by_heading("code")
        win.refresh_locations()
        win.locations_table.selectRow(win.locations_model.index_of_key("LOC9"))
        self.assertEqual(win._selected_location_code(), "LOC9")
        self.assertTrue(win._delete_selected_location())
        self.assertTrue(direct.delete_location("LOC9"))
        self.assertEqual(len(win.refresh_locations()), 2)
        self.assertIn("Deleted location LOC9", win.status_text)
        # no selection -> clean status message
        win.show_locations()
        win.locations_table.clearSelection()
        win.locations_table.setCurrentIndex(win.locations_model.index(-1, -1))
        self.assertIsNone(win._delete_selected_location())
        self.assertIn("Select a location row first", win.status_text)
        # empty code save error
        win.loc_code_edit.setText("")
        self.assertIsNone(win.save_location_form())
        self.assertIn("LOCATION SAVE FAILED", win.status_text)


class PricingTests(PortTestCase):
    def test_pricing_editor_calculations_and_save_parity(self):
        win, direct = self.make_pair()
        win.show_price_editor()
        self.assertEqual(win.screen, "price_editor")
        self.assertEqual(win.price_desc_label.text(), "(load an item code)")
        self.assertIsNone(win.load_price_item())
        self.assertIn("Enter an item code first", win.status_text)
        self.assertIsNone(win.load_price_item("MISSING-ITEM"))
        self.assertIn("*** Item not found: MISSING-ITEM ***", win.status_text)
        win.price_code_edit.setText(ALPHA)
        item = win.load_price_item()
        self.assertEqual(item["code"], ALPHA)
        self.assertEqual(win.price_desc_label.text(), f"Test Alpha  ({ALPHA})")
        self.assertEqual(win.price_cost_edit.text(), "1.00")
        self.assertEqual(win.price_margin_edit.text(), "20")
        self.assertEqual(win.price_srp_edit.text(), "2.50")
        self.assertEqual(win.price_sale_edit.text(), "")
        self.assertIn("Test Alpha", win.price_desc_label.text())
        self.assertIn("Loaded pricing for", win.status_text)
        # cost + margin -> SRP
        win.price_cost_edit.setText("1.00")
        win.price_margin_edit.setText("40")
        self.assertEqual(win.calc_srp_from_margin(), 1.67)
        self.assertEqual(win.price_srp_edit.text(), "1.67")
        self.assertIn("Calculated SRP $1.67", win.status_text)
        win.price_margin_edit.setText("100")
        self.assertIsNone(win.calc_srp_from_margin())
        self.assertIn("margin must be less than 100%", win.status_text)
        win.price_cost_edit.setText("")
        win.price_margin_edit.setText("40")
        self.assertIsNone(win.calc_srp_from_margin())
        self.assertIn("Enter Unit Cost and Margin %", win.status_text)
        # cost + SRP -> margin
        win.price_cost_edit.setText("1.00")
        win.price_srp_edit.setText("2.00")
        self.assertEqual(win.calc_margin_from_price(), 50.0)
        self.assertEqual(win.price_margin_edit.text(), "50")
        self.assertIn("Calculated margin 50%", win.status_text)
        win.price_cost_edit.setText("")
        self.assertIsNone(win.calc_margin_from_price())
        self.assertIn("Enter Unit Cost and Unit SRP", win.status_text)
        # save pricing (parity with direct update_item_fields)
        updates = {"unit_cost": "1.10", "margin": "35", "unit_srp": "1.69",
                   "sale_price": "1.25", "sale_starts": "12/01/2026", "sale_ends": "12/31/2026"}
        win.price_cost_edit.setText(updates["unit_cost"])
        win.price_margin_edit.setText(updates["margin"])
        win.price_srp_edit.setText(updates["unit_srp"])
        win.price_sale_edit.setText(updates["sale_price"])
        win.price_starts_edit.setText(updates["sale_starts"])
        win.price_ends_edit.setText(updates["sale_ends"])
        saved = win.save_price_form()
        direct_item = direct.update_item_fields(ALPHA, updates)
        self.assertEqual(saved["unit_cost"], direct_item["unit_cost"])
        self.assertEqual(saved["unit_srp"], direct_item["unit_srp"])
        self.assertEqual(saved["sale_price"], direct_item["sale_price"])
        self.assertEqual(saved["sale_starts"], "2026-12-01")
        self.assertEqual(saved["sale_ends"], "2026-12-31")
        self.assertEqual(saved["margin"], 35.0)
        self.assertEqual((saved["unit_cost"], saved["unit_srp"], saved["sale_price"],
                          saved["sale_starts"], saved["sale_ends"]),
                         (direct_item["unit_cost"], direct_item["unit_srp"],
                          direct_item["sale_price"], direct_item["sale_starts"],
                          direct_item["sale_ends"]))
        self.assertIn("Pricing saved for", win.status_text)
        # existing sale window prefills in US date format
        win.show_price_editor(SALE_ITEM)
        self.assertEqual(win.price_code_edit.text(), SALE_ITEM)
        self.assertEqual(win.price_sale_edit.text(), "4.00")
        self.assertEqual(win.price_starts_edit.text(), "12/01/2026")
        self.assertEqual(win.price_ends_edit.text(), "12/31/2026")
        # save without a loaded item
        win2 = self.make_window("nocode.db")
        win2.show_price_editor()
        win2._price_code = None
        self.assertIsNone(win2.save_price_form())
        self.assertIn("Load an item before saving pricing", win2.status_text)
        win2.show_pricing()
        self.assertEqual(win2.screen, "pricing")
        self.assertIn(">>> Process Price / Sale Files <<<", win2.header_center.text())


class ReplaceTextTests(PortTestCase):
    def test_replace_text_screen_parity(self):
        win, direct = self.make_pair()
        win.show_replace_text()
        self.assertEqual(win.screen, "replace_text")
        self.assertEqual(set(win.replace_field_checks), {"description", "pack_size", "receipt_desc"})
        self.assertTrue(all(box.isChecked() for box in win.replace_field_checks.values()))
        win.replace_search_edit.setText("Test")
        win.replace_with_edit.setText("Demo")
        res = win.replace_text_form()
        direct_res = direct.replace_item_text("Test", "Demo",
                                               fields=("description", "pack_size", "receipt_desc"))
        self.assertEqual(res["changed"], direct_res["changed"])
        self.assertEqual(res["fields"], direct_res["fields"])
        self.assertEqual(res["changed"], 5)
        self.assertIn("Replaced 'Test' with 'Demo' in 5 item(s)", win.status_text)
        self.assertEqual(win.db.get_item(ALPHA)["description"], "Demo Alpha")
        self.assertEqual(direct.get_item(ALPHA)["description"], "Demo Alpha")
        # field filter: only description + pack size
        win.replace_field_checks["receipt_desc"].setChecked(False)
        win.replace_search_edit.setText("Demo")
        win.replace_with_edit.setText("Test")
        res = win.replace_text_form()
        self.assertEqual(res["fields"], ["description", "pack_size"])
        direct.replace_item_text("Demo", "Test", fields=("description", "pack_size"))
        self.assertEqual(win.db.get_item(ALPHA)["description"], "Test Alpha")
        # validation errors
        win.replace_search_edit.setText("")
        self.assertIsNone(win.replace_text_form())
        self.assertIn("REPLACE FAILED", win.status_text)
        win.replace_search_edit.setText("Test")
        for box in win.replace_field_checks.values():
            box.setChecked(False)
        self.assertIsNone(win.replace_text_form())
        self.assertIn("no valid text fields selected", win.status_text)


class ReportTests(PortTestCase):
    def test_reports_all_kinds_and_date_entries(self):
        win = self.make_window()
        win.show_register()
        win.ring_item(BETA, "1")
        win.tender_sale("cash")
        win.show_reports("recap")
        self.assertEqual(win.screen, "reports")
        self.assertIn(">>> Reports / Labels / Graphs <<<", win.header_center.text())
        self.assertEqual(win._report_kind, "recap")
        self.assertEqual([t for t, _b in win.choice_buttons], ["Generate", "Back", "Main Menu"])
        expected = {
            "recap": win.db.sales_recap_text(date_from=None, date_to=None),
            "dept": win.db.department_sales_text(date_from=None, date_to=None),
            "movement": win.db.export_movement_text(today=None),
            "returns": win.db.returns_report_text(date_from=None, date_to=None),
            "top": win.db.top_items_report_text(limit=15, date_from=None, date_to=None),
            "valuation": win.db.inventory_valuation_text(),
            "missing-cost": win.db.items_missing_cost_text(),
            "on-sale": win.db.items_on_sale_text(None),
        }
        for kind, text in expected.items():
            got = win.generate_report(kind)
            self.assertEqual(got, text, f"report mismatch for {kind}")
            self.assertTrue(text.strip())
        win.show_reports("valuation")
        self.assertEqual(win.report_text.toPlainText(), expected["valuation"])
        self.assertIn("SALES", expected["recap"])
        self.assertIn("NET SALES LESS RETURNS", expected["recap"])
        self.assertEqual(win.generate_report("bogus"), "Unknown report: bogus\n")
        # date entries passed to show_reports seed the initial render only
        win.show_reports("recap", date_from="2026-01-01", date_to="2026-01-31")
        self.assertEqual(win.report_from_edit.text(), "2026-01-01")
        self.assertEqual(win.report_to_edit.text(), "2026-01-31")
        self.assertEqual(win.report_text.toPlainText(), win.db.sales_recap_text(
            date_from="2026-01-01", date_to="2026-01-31"))
        self.assertIn("Transactions : 0", win.report_text.toPlainText())
        # upstream Tk's Generate buttons ignore the From/Thru entries
        win.report_from_edit.setText("2026-12-31")
        win.report_to_edit.setText("2026-12-31")
        dict(win.choice_buttons)["Generate"].click()
        undated = win.db.sales_recap_text(date_from=None, date_to=None)
        self.assertEqual(win.report_text.toPlainText(), undated)
        self.assertIn("Transactions : 1", undated)
        self.assertNotEqual(undated, win.db.sales_recap_text(
            date_from="2026-12-31", date_to="2026-12-31"))
        # the date-row [Generate] button ignores the entries too
        gen_btns = [b for b in win.content.findChildren(QPushButton)
                    if b.text() == "[Generate]"]
        self.assertEqual(len(gen_btns), 1)
        win.report_from_edit.setText("2026-01-01")
        win.report_to_edit.setText("2026-01-31")
        gen_btns[0].click()
        self.assertEqual(win.report_text.toPlainText(), undated)
        # report switch button click keeps navigation working (empty report names)
        for code in ("3.1", "3.2", "3.4", "3.7", "6.5", "8.10.2"):
            win.show_main_menu()
            self.assertTrue(win.execute_menu_command(code))
            self.assertEqual(win.screen, "reports")


class SystemAndOtherTests(PortTestCase):
    def test_constants_backup_and_scope_pages(self):
        win, direct = self.make_pair()
        win.show_constants()
        self.assertEqual(win.screen, "constants")
        self.assertEqual(win.const_edits["store_name"].text(), "CoPOS Sim Store")
        self.assertEqual(win.const_edits["tax_rate"].text(), "7.0")
        self.assertEqual(win.const_edits["member_discount_rate"].text(), "10.0")
        win.const_edits["store_name"].setText("Test Store")
        win.const_edits["tax_rate"].setText("8.5")
        win.const_edits["member_discount_rate"].setText("5")
        res = win.save_constants_form()
        self.assertEqual(res, {"store_name": "Test Store", "tax_rate": 8.5,
                               "member_discount_rate": 5.0})
        direct.set_meta("store_name", "Test Store")
        direct.set_meta("tax_rate", "8.5")
        direct.set_meta("member_discount_rate", "5.0")
        self.assertEqual(win.sim_db.get_meta("store_name"), "Test Store")
        self.assertEqual(direct.get_meta("store_name"), "Test Store")
        self.assertEqual(win.sim_db.get_meta("tax_rate"), "8.5")
        self.assertEqual(direct.get_meta("tax_rate"), "8.5")
        self.assertIn("Constants saved: store='Test Store' tax=8.5% member discount=5%", win.status_text)
        # validation paths
        win.const_edits["tax_rate"].setText("abc")
        self.assertIsNone(win.save_constants_form())
        self.assertIn("must be numbers", win.status_text)
        win.const_edits["tax_rate"].setText("7")
        win.const_edits["member_discount_rate"].setText("-1")
        self.assertIsNone(win.save_constants_form())
        self.assertIn("Rates cannot be negative", win.status_text)
        # backup creates a real SQLite copy; live DB target is rejected
        target = self.path("backup-test.db")
        out = win.backup_database(target)
        self.assertEqual(os.path.abspath(out), os.path.abspath(target))
        self.assertIn("Database backed up to", win.status_text)
        con = sqlite3.connect(target)
        try:
            self.assertEqual(con.execute("SELECT value FROM meta WHERE key='store_name'").fetchone()[0],
                             "Test Store")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM items").fetchone()[0], 5)
        finally:
            con.close()
        self.assertIsNone(win.backup_database(win.db_path))
        self.assertIn("BACKUP FAILED", win.status_text)
        # scope pages (disk usage / item count) return via Esc to System menu
        win.show_disk_usage()
        self.assertEqual(win.screen, "help")
        self.assertEqual(win._scope_back, win.show_system_menu)
        texts = " ".join(label_texts(win))
        self.assertIn("Simulator database:", texts)
        self.assertIn("Items: 5", texts)
        self.assertIn("App databases path:", texts)
        self.assertTrue(win.go_back())
        self.assertEqual(win.screen, "system_menu")
        win.show_item_count_info()
        self.assertEqual(win.screen, "help")
        self.assertIn("Item count: 5 items", " ".join(label_texts(win)))
        self.assertIn("Active items: 5", " ".join(label_texts(win)))
        self.assertTrue(win.go_back())
        self.assertEqual(win.screen, "system_menu")
        win.show_system_menu()
        self.assertEqual(len(win.menu_option_buttons), 12)
        win.show_main_menu()
        self.assertTrue(win.execute_menu_command("9.1"))
        self.assertEqual(win.screen, "constants")

    def test_calculator_and_departments(self):
        win = self.make_window()
        win.show_calculator()
        self.assertEqual(win.screen, "calculator")
        self.assertEqual(win.calc_result_label.text(), "Enter cost and price, then Calculate.")
        self.assertIsNone(win.calculate_margin())
        self.assertEqual(win.calc_result_label.text(), "Enter a valid positive cost and selling price.")
        win.calc_cost_edit.setText("0")
        win.calc_price_edit.setText("2")
        self.assertIsNone(win.calculate_margin())
        win.calc_cost_edit.setText("1.00")
        win.calc_price_edit.setText("1.67")
        res = win.calculate_margin()
        self.assertEqual(res, {"margin": 40.12, "markup": 67.0, "profit": 0.67})
        self.assertIn("Margin: 40.12%", win.calc_result_label.text())
        self.assertIn("Markup: 67.00%", win.calc_result_label.text())
        self.assertTrue(win.status_text.startswith("10.8.1 Margin:"))
        # departments scope page
        win.show_departments()
        self.assertEqual(win.screen, "help")
        text = " ".join(label_texts(win))
        self.assertIn("Department list", text)
        self.assertIn("5 item(s)", text)
        self.assertIn("17 departments", text)
        self.assertEqual(win._scope_back, win.show_other_menu)
        self.assertIn(">>> Department List <<<", win.header_center.text())
        self.assertTrue(win.go_back())
        self.assertEqual(win.screen, "other_menu")


class ImportExportTests(PortTestCase):
    def test_export_files_import_roundtrip_and_errors(self):
        win = self.make_window("source.db")
        win.show_register()
        win.ring_item(ALPHA, "1")
        win.tender_sale("cash")
        exports = {
            "items": ("ITEMS001.TXT", win.db.export_items_text()),
            "categories": ("ITMCAT.TXT", win.db.export_categories_text()),
            "pricing": ("IPTMP001.TXT", win.db.export_pricing_text()),
            "movement": ("MOVEMENT.TXT", win.db.export_movement_text()),
        }
        win.show_export()
        self.assertEqual(win.screen, "export")
        self.assertEqual(win.default_export_name("items"), "ITEMS001.TXT")
        self.assertEqual(win.default_export_name("counts", "2026-12"), "IN202612.TXT")
        self.assertEqual(win.default_export_name("tlog", date=TODAY), "tx121526.txt")
        self.assertEqual(win.default_export_name("bogus"), "EXPORT.TXT")
        paths = {}
        for kind, (filename, expected) in exports.items():
            path = self.path("export-" + filename)
            res = win.do_export(kind, path)
            self.assertEqual(res["kind"], kind)
            self.assertEqual(res["chars"], len(expected))
            self.assertEqual(res["path"], os.path.abspath(path))
            with open(path, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), expected)
            paths[kind] = path
        counts_path = self.path("IN202612.TXT")
        res = win.do_export("counts", counts_path, month="2026-12")
        self.assertEqual(res["kind"], "counts")
        with open(counts_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), win.db.export_counts_text("2026-12"))
        tlog_path = self.path("tx121526.txt")
        res = win.do_export("tlog", tlog_path, date=TODAY)
        self.assertEqual(res["kind"], "tlog")
        with open(tlog_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), win.db.export_tlog_text(TODAY))
        self.assertIn("=== EXPORTED items:", win.export_log.toPlainText())
        bad = win.do_export("bogus", self.path("bogus.txt"))
        self.assertIn("error", bad)
        self.assertIn("unknown export kind", bad["error"])
        self.assertIn("EXPORT FAILED", win.status_text)
        # import into an empty simulator DB through the 10.6.1 screen
        target = self.make_window("target.db", fixture=False)
        target.show_import()
        self.assertEqual(target.screen, "import")
        res = target.do_import_file(paths["items"])
        self.assertEqual(res["kind"], "items")
        self.assertGreaterEqual(res.get("added", 0), 5)
        self.assertEqual(target.db.item_count(), 5)
        self.assertIsNotNone(target.db.get_item(ALPHA))
        self.assertEqual(target._last_import_result, res)
        self.assertIn("=== IMPORTED", target.import_log.toPlainText())
        res_cat = target.do_import_file(paths["categories"])
        self.assertIn(res_cat["kind"], ("categories", "category"))
        self.assertGreaterEqual(target.db.category_count(), 2)
        res_counts = target.do_import_file(counts_path, kind="counts")
        self.assertEqual(res_counts["kind"], "counts")
        # pricing screen imports into pricing_log
        target.show_pricing()
        res_pricing = target.do_import_file(paths["pricing"])
        self.assertEqual(res_pricing["kind"], "pricing")
        self.assertIn("=== IMPORTED", target.pricing_log.toPlainText())
        # junk file reports an error cleanly
        junk = self.path("junk.txt")
        with open(junk, "w", encoding="utf-8") as fh:
            fh.write("not a copos file at all\n")
        target.show_import()
        res_bad = target.do_import_file(junk)
        self.assertTrue(res_bad.get("error"))
        self.assertIn("unsupported import kind", res_bad["error"])
        self.assertTrue(target.status_text.startswith("*** unsupported import kind"))


class HelpAndCliTests(PortTestCase):
    def test_help_scope_page(self):
        win = self.make_window()
        self.assertTrue(win.execute_menu_command("11"))
        self.assertEqual(win.screen, "help")
        self.assertIn(">>> Help and Resources <<<", win.header_center.text())
        text_view = win.content.findChild(QPlainTextEdit)
        self.assertIsNotNone(text_view)
        text = text_view.toPlainText()
        self.assertIn("MENU MAP", text)
        self.assertIn("TWO DATA SOURCES", text)
        self.assertIn("CoPOS clean-room simulator", text)
        self.assertIsNone(win._scope_back)
        self.assertEqual([t for t, _b in win.choice_buttons], ["Back", "Main Menu"])
        self.assertTrue(win.go_back())
        self.assertEqual(win.screen, "main_menu")
        win.show_database_menu()
        # 4.7 is a clickable option line in Tk (numeric dispatch does not resolve it)
        dict(win.menu_option_buttons)["4.7"].click()
        self.assertEqual(win.screen, "help")
        self.assertIn("Units of Sale", win.header_center.text())
        self.assertIn("CoPOS units of sale", " ".join(label_texts(win)))
        self.assertTrue(win.go_back())
        self.assertEqual(win.screen, "main_menu")
        win.show_database_menu()
        self.assertFalse(win.execute_menu_command("4.7"))
        self.assertEqual(win.screen, "database_menu")
        self.assertIn("Invalid option: 4.7", win.status_text)

    def test_cli_parser_defaults_and_today_validation(self):
        args = copos_app.parse_args([])
        self.assertIsNone(args.db)
        self.assertIsNone(args.app_db)
        self.assertIsNone(args.today)
        self.assertFalse(args.demo)
        self.assertEqual(args.source, "copos")
        args = copos_app.parse_args(
            ["--db", "/tmp/sim.db", "--demo", "--today", "2026-12-15",
             "--app-db", "/tmp/apps", "--source", "app"])
        self.assertEqual(args.db, "/tmp/sim.db")
        self.assertEqual(args.app_db, "/tmp/apps")
        self.assertEqual(args.today, "2026-12-15")
        self.assertTrue(args.demo)
        self.assertEqual(args.source, "app")
        # MM/DD/YYYY is normalised; garbage is rejected by argparse
        self.assertEqual(copos_app.parse_args(["--today", "12/15/2026"]).today, "2026-12-15")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                copos_app.parse_args(["--today", "not-a-date"])
        # default DB path lives under apps/copos_sim/data (gitignored) and the
        # app DB default resolves the sibling inventory repo's databases folder
        self.assertEqual(Path(copos_app.DEFAULT_DB_PATH),
                         Path(copos_app.HERE).parent / "copos-sim.db")
        self.assertEqual(os.path.basename(default_app_db_dir().rstrip(os.sep)), "databases")


class TkParityFeatureMapTests(PortTestCase):
    """Feature-map tests cross-checked against upstream ``copos-sim/sim_app.py``."""

    UPSTREAM_MAIN_DISPATCH = [
        "0", "1", "1.1", "2", "3", "3.1", "3.2", "3.4", "3.7", "4", "4.1", "4.2", "4.6",
        "5", "6", "6.1", "6.1.1", "6.1.2", "6.1.3", "6.5", "6.8", "6.9", "7", "8", "8.1",
        "8.2", "8.9", "8.10.1", "8.10.7", "8.10.2", "9", "9.1", "9.1.1", "9.8", "9.8.1",
        "10", "10.6", "10.6.1", "10.6.2", "10.7", "10.8.1", "10.9", "11", "12",
        "logout", "exit", "quit",
    ]
    UPSTREAM_SUBMENU_DISPATCH = {
        "show_database_menu": ["4.1", "4.2", "4.6", "4", "0", "back"],
        "show_inventory_menu": ["6.1", "6.1.1", "6.1.2", "6.1.3", "6.2", "6.2.1", "6.5",
                                "6.8", "6.9", "6", "0"],
        "show_pricing_menu": ["8.1", "8.2", "8.9", "8.10.1", "8.10.7", "8.10.2", "8", "0"],
        "show_system_menu": ["9.1", "9.1.1", "9.8.1", "9.8.3", "9.10.6", "9", "0"],
        "show_other_menu": ["10.6.1", "10.6", "10.6.2", "10.7", "10.8.1", "10.9", "10", "0"],
    }
    UPSTREAM_OPTION_LABELS = {
        "show_main_menu": [
            "*1) Register", "*2) Receivables (IOUs)", "*3) Reports/Labels/Graphs",
            "*4) Database", "*5) Special Orders", "*6) Inventory/Item", "*7) Membership",
            "*8) Pricing/Margin", "*9) System Maintenance", "*10) Other/Custom/Controller",
            "*11) Help and Resources", " 13) Controller (server console)", " 12) LOG OUT",
        ],
        "show_database_menu": [
            "*4.1) ITEM  — add / edit / query / merge / delete",
            "*4.2) ITEM CATEGORY  — add / edit / merge / delete",
            "*4.6) IN-STORE LOCATION  — locations file",
            " 4.7) Units of Sale (EA / LBS / …)",
            " 4.11) EMPLOYEES — EMPS####.TXT reference",
        ],
        "show_inventory_menu": [
            "*6.1.1) PERIODIC — ENTER MANY COUNTS",
            "*6.1.2) PERIODIC — ENTER SINGLE COUNTS",
            "*6.1.3) PERIODIC — EXPORT COUNT (INYYYYMM.TXT)",
            " 6.2.1) LOCATION — ASSIGN LOCATIONS",
            " 6.5) INVENTORY VALUATION / STATUS",
            " 6.8) EXPORT ITEMS (ITEMS001.TXT)",
            " 6.9) REPLACE TEXT IN ITEMS",
            " 6.21) EXPORT ITEMS (ITEMS###.TXT)",
            " 6.26) IMPORT INGREDIENTS",
            " 6.10) INACTIVATE ITEMS",
        ],
        "show_pricing_menu": [
            "*8.1) ITEM PRICES — cost / margin / SRP",
            "*8.2) SALE PRICES — sale price and date window",
            "*8.9) PROCESS FILES — price change / sale files",
            " 8.10.1) INQUIRIES — ITEM PRICES",
            " 8.10.2) INQUIRIES — ITEMS ON SALE",
            " 8.10.7) INQUIRIES — ITEMS MISSING COST",
            " 8.8.1) CAP / TPR SALE PRICE FILE",
            " 8.8.2) TPR / TEMPORARY PRICE REDUCTION",
            " 8.9.8) PROCESS SALE FILES (SA######.TXT)",
            " 8.9.9) PROCESS PRICE FILES (IPTMP###.TXT)",
        ],
        "show_system_menu": [
            "*9.1) CONFIGURATION — EDIT CONSTANTS",
            "*9.8.1) DATABASE — BACKUP / RESTORE (backup)",
            " 9.8.3) DATABASE — DISK USAGE",
            " 9.10.6) HIDDEN OPTIONS — ITEM COUNT",
            " 9.4) SERVER DEVICES — 15 stations max",
            " 9.5) COPOS STATIONS — 100-114",
            " 9.8) FILE TRANSFER PATHS — C: POS / D: USB",
            " 9.15) DAILY EXPORT TABLE (USB)",
            " 9.16) EMAIL EXPORT TABLES (PDF/XLS)",
            " 9.20) SYSTEM PATH MAP",
            " 9.22) EXPORT MEMBERS / PAYMENTS (MPMTS)",
            " 9.24) CUSTOM EXPORTS / IMPORTS",
        ],
        "show_other_menu": [
            "*10.6.1) FILE IMPORT — CoPOS exports / templates",
            "*10.6.2) FILE EXPORT — CoPOS-compatible files",
            "*10.8.1) CALCULATORS — MARGIN / MARKUP",
            "*10.9) DEPARTMENT LIST",
            " 10.10) APP <-> CoPOS CATALOG AUDIT (clean-room)",
            " 10.5) CoSAT — laptop inventory/remote register",
            " 10.14) REMOTE REGISTER / WEIGH STATION",
            " 10.17) RENAME SALES / PRICING FILES",
            " 10.20) VIEW CONTROLLER STATUS",
            " 10.28) VIEW CONTROLLER CHANNEL STATUS",
            " 10.30) VIEW LIST OF FILES ON USB",
            " 10.31) CoPOS COMPANION",
        ],
    }
    UPSTREAM_SCREEN_BARS = {
        "show_register": ["Ring Item", "Tender Cash", "Tender Card", "Return Sale",
                          "Price Check", "Void Last", "Clear Sale", "BACK"],
        "show_items": ["Add", "Edit", "Delete", "Merge", "Back", "Main Menu"],
        "show_item_editor": ["Save", "Save & Continue", "Cancel", "Back", "Main Menu"],
        "show_merge_items": ["Merge", "Cancel", "Main Menu"],
        "show_categories": ["Add", "Edit", "Delete", "Merge", "Refresh", "Back", "Main Menu"],
        "show_category_editor": ["Save", "Cancel", "Main Menu"],
        "show_merge_categories": ["Merge", "Cancel", "Main Menu"],
        "show_locations": ["Save Location", "Delete Selected", "Refresh", "Back", "Main Menu"],
        "show_inventory": ["Enter Count", "Export Count", "Refresh", "Back", "Main Menu"],
        "show_pricing": ["Price File", "Sale File", "Back", "Main Menu"],
        "show_price_editor": ["Save Pricing", "Load Item", "Back", "Main Menu"],
        "show_replace_text": ["Replace", "Back", "Main Menu"],
        "show_import": ["Import File", "Back", "Main Menu"],
        "show_export": ["Export File", "Back", "Main Menu"],
        "show_reports": ["Generate", "Back", "Main Menu"],
        "show_constants": ["Save Constants", "Back", "Main Menu"],
        "show_calculator": ["Calculate", "Back", "Main Menu"],
        "show_help": ["Back", "Main Menu"],
    }

    def bar_labels(self, win):
        return [text for text, _btn in win.choice_buttons]

    def test_upstream_menu_numbers_aliases_and_option_labels(self):
        win = self.make_window("menus1.db")
        win.show_main_menu()
        self.assertTrue(set(self.UPSTREAM_MAIN_DISPATCH).issubset(win._menu_dispatch))
        # every upstream main-menu command (except the four close aliases) resolves
        for code in self.UPSTREAM_MAIN_DISPATCH:
            if code in ("12", "logout", "exit", "quit"):
                continue
            win.show_main_menu()
            self.assertTrue(win.execute_menu_command(code), code)
        # close aliases dispatch to _on_close
        closed: list[bool] = []
        win._on_close = lambda: closed.append(True)
        for code in ("12", "logout", "exit", "quit"):
            win.show_main_menu()
            self.assertTrue(win.execute_menu_command(code), code)
        self.assertEqual(closed, [True, True, True, True])
        # submenu dispatch tables: every upstream key resolves
        win = self.make_window("menus2.db")
        for method, codes in self.UPSTREAM_SUBMENU_DISPATCH.items():
            for code in codes:
                getattr(win, method)()
                if code == "9.8.1":
                    # 9.8.1 opens the backup save dialog; stub the handler
                    hits: list[bool] = []
                    win.backup_clicked = lambda: hits.append(True)
                    win.show_system_menu()
                    self.assertIn("9.8.1", win._menu_dispatch)
                    self.assertTrue(win.execute_menu_command(code), f"{method}:{code}")
                    self.assertEqual(hits, [True])
                    continue
                self.assertTrue(win.execute_menu_command(code), f"{method}:{code}")
        # option-line labels match upstream (and stay clickable, incl. 4.7)
        win = self.make_window("menus3.db")
        for method, expected in self.UPSTREAM_OPTION_LABELS.items():
            getattr(win, method)()
            labels = [btn.text() for _key, btn in win.menu_option_buttons]
            self.assertEqual(labels, expected, method)
        # numeric option paths that Tk does not resolve
        win.show_database_menu()
        self.assertFalse(win.execute_menu_command("4.7"))
        self.assertIn("Invalid option: 4.7", win.status_text)

    def test_choice_bar_persists_on_menus_like_tk(self):
        win = self.make_window()
        self.assertEqual(win.choice_buttons, [])   # Tk's initial shell has an empty bar
        win.show_register()
        register_bar = self.bar_labels(win)
        win.show_main_menu()
        self.assertEqual(win.screen, "main_menu")
        self.assertEqual(self.bar_labels(win), register_bar)
        # retained bar button from a destroyed screen must not raise
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        dict(win.choice_buttons)["Ring Item"].click()
        self.assertEqual(win.screen, "main_menu")
        self.assertIn("previous screen", win.status_text)
        # scope page bar also persists when returning to the main menu
        win.show_database_menu()
        dict(win.menu_option_buttons)["4.7"].click()
        scope_bar = self.bar_labels(win)
        self.assertEqual(scope_bar, ["BACK", "MAIN MENU"])
        win.go_back()
        self.assertEqual(self.bar_labels(win), scope_bar)
        # menu-to-menu navigation leaves the last screen bar untouched
        win.show_register()
        win.show_database_menu()
        self.assertEqual(self.bar_labels(win), register_bar)

    def test_screen_choice_bars_match_upstream(self):
        win = self.make_window()
        for method, expected in self.UPSTREAM_SCREEN_BARS.items():
            getattr(win, method)()
            self.assertEqual(self.bar_labels(win), expected, method)
        win.show_scope("9.8.3) Database — Disk Usage", "synthetic disk usage")
        self.assertEqual(self.bar_labels(win), ["BACK", "MAIN MENU"])

    def test_double_click_edits_items_and_categories(self):
        win = self.make_window()
        win.show_items()
        idx = win.items_model.index_of_key(ALPHA)
        win.items_table.selectRow(idx)
        win.items_table.doubleClicked.emit(win.items_model.index(idx, 0))
        self.assertEqual(win.screen, "item_editor")
        self.assertEqual(win._item_editor_code, ALPHA)
        self.assertEqual(win.item_edits["description"].text(), "Test Alpha")
        # double-click with no selected row -> status hint, stays on list
        win.show_items()
        win.items_table.clearSelection()
        win.items_table.setCurrentIndex(win.items_model.index(-1, -1))
        win.items_table.doubleClicked.emit(win.items_model.index(0, 0))
        self.assertEqual(win.screen, "items")
        self.assertIn("Select an item row first", win.status_text)
        win.show_categories()
        idx = win.cats_model.index_of_key("CAT1")
        win.cats_table.selectRow(idx)
        win.cats_table.doubleClicked.emit(win.cats_model.index(idx, 0))
        self.assertEqual(win.screen, "category_editor")
        self.assertEqual(win._category_editor_code, "CAT1")
        self.assertEqual(win.category_edits["description"].text(), "Test Category")

    def test_f5_f6_f10_are_label_only_like_tk(self):
        # upstream sim_app.py binds only Escape, Return/KP_Enter, menu labels
        # (Button-1) and items/categories Double-1 — no F5/F6/F10 shortcut.
        win = self.make_window()
        win.show_items()
        before_status = win.status_text
        for key in (Qt.Key.Key_F5, Qt.Key.Key_F6, Qt.Key.Key_F10):
            win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
            self.assertEqual(win.screen, "items")
            self.assertEqual(win.status_text, before_status)
        # F10 in the main header still leaves the current screen alone
        win.show_main_menu()
        win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F10,
                                    Qt.KeyboardModifier.NoModifier))
        self.assertEqual(win.screen, "main_menu")

    def test_price_editor_save_uses_typed_code_like_tk(self):
        win = self.make_window()
        win.show_price_editor()
        self.assertIsNone(win._price_code)
        win.price_code_edit.setText(ALPHA)
        win.price_cost_edit.setText("1.20")
        win.price_srp_edit.setText("2.00")
        first = win.save_price_form()
        self.assertEqual(first["code"], ALPHA)
        # upstream save does not pin _price_code when no Load happened
        self.assertIsNone(win._price_code)
        self.assertAlmostEqual(win.db.get_item(ALPHA)["unit_srp"], 2.0)
        # retarget simply by editing the Item Code entry
        win.price_code_edit.setText(BETA)
        win.price_cost_edit.setText("1.70")
        win.price_srp_edit.setText("3.25")
        second = win.save_price_form()
        self.assertEqual(second["code"], BETA)
        self.assertAlmostEqual(win.db.get_item(BETA)["unit_srp"], 3.25)
        self.assertAlmostEqual(win.db.get_item(ALPHA)["unit_srp"], 2.0)
        # an explicit Load pins _price_code; changing the entry no longer retargets
        win.show_price_editor(ALPHA)
        self.assertEqual(win._price_code, ALPHA)
        win.price_code_edit.setText(BETA)
        win.price_srp_edit.setText("2.75")
        third = win.save_price_form()
        self.assertEqual(third["code"], ALPHA)
        self.assertAlmostEqual(win.db.get_item(ALPHA)["unit_srp"], 2.75)

    def test_backup_clicked_uses_tk_default_filename_and_cancel(self):
        win = self.make_window()
        target = self.path("bk-test.db")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(target, "")) as mock_dlg:
            out = win.backup_clicked()
            self.assertEqual(os.path.abspath(out), os.path.abspath(target))
            self.assertEqual(mock_dlg.call_args[0][2], "ITEMS001-backup.db")
        with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")) as mock_dlg:
            self.assertIsNone(win.backup_clicked())
            self.assertEqual(mock_dlg.call_args[0][2], "ITEMS001-backup.db")


    def test_reference_screens_global_commands_controller_and_new_reports(self):
        app_dir = make_app_db_dir(self.tmp)
        win = self.make_window(app_db_dir=app_dir)
        self.assertTrue(win.execute_menu_command(".v"))
        self.assertEqual(win.screen, "reference")
        self.assertEqual(win._reference_code, ".v")
        self.assertIn("4.4", win._reference_text(".v")[2])
        self.assertTrue(win.execute_menu_command(".o"))
        self.assertEqual(win._reference_code, "11.10")
        self.assertTrue(win.execute_menu_command("on"))
        self.assertEqual(win._reference_code, "on")
        self.assertTrue(win.execute_menu_command("9.8"))
        self.assertEqual(win._reference_code, "9.8")
        self.assertTrue(win.execute_menu_command("10.20"))
        self.assertEqual(win._reference_code, "10.20")
        self.assertTrue(win.execute_menu_command("13"))
        self.assertEqual(win.screen, "controller")
        self.assertIn("13.1", win._menu_dispatch)
        self.assertIn("13.6", win._menu_dispatch)
        self.assertTrue(win.execute_menu_command("13.1"))
        self.assertEqual(win.screen, "reference")
        self.assertEqual(win._reference_code, "13.1")
        self.assertTrue(win.go_back())
        self.assertEqual(win.screen, "controller")
        self.assertTrue(win.execute_menu_command("10.10"))
        self.assertEqual(win.screen, "reports")
        self.assertEqual(win._report_kind, "reconcile")
        self.assertIn("CLEAN-ROOM APP INVENTORY", win.report_text.toPlainText())
        win.show_main_menu()
        self.assertTrue(win.execute_menu_command("3.21"))
        self.assertEqual(win.screen, "reports")
        self.assertEqual(win._report_kind, "daily")
        self.assertIn("Daily Sales (Movement) By Item", win.report_text.toPlainText())
        win.show_main_menu()
        self.assertFalse(win.execute_menu_command("bogus"))

class SortingHelperTests(unittest.TestCase):
    def test_sort_helpers_toggle_blanks_and_numeric_parsing(self):
        self.assertEqual(sort_cell_value("$1,234.50", numeric=True), (0, 1234.5))
        self.assertEqual(sort_cell_value("33%", numeric=True), (0, 33.0))
        self.assertEqual(sort_cell_value("abc", numeric=True), (1, "abc"))
        self.assertEqual(sort_cell_value("Beta", numeric=False), (0, "beta"))
        key_map = {
            "name": (lambda r: r.get("name"), False),
            "qty": (lambda r: r.get("qty"), True),
        }
        rows = [
            {"id": 1, "name": "beta", "qty": "10"},
            {"id": 2, "name": "", "qty": None},
            {"id": 3, "name": "Alpha", "qty": "$2.50"},
            {"id": 4, "name": "gamma", "qty": "  "},
        ]
        self.assertEqual([r["id"] for r in sort_rows_for(rows, key_map, {"col": None})],
                         [1, 2, 3, 4])
        self.assertEqual([r["id"] for r in sort_rows_for(rows, key_map, {"col": "unknown"})],
                         [1, 2, 3, 4])
        asc = sort_rows_for(rows, key_map, {"col": "name", "desc": False})
        self.assertEqual([r["id"] for r in asc], [3, 1, 4, 2])  # blanks last
        desc = sort_rows_for(rows, key_map, {"col": "name", "desc": True})
        self.assertEqual([r["id"] for r in desc], [4, 1, 3, 2])  # blanks still last
        asc_qty = sort_rows_for(rows, key_map, {"col": "qty", "desc": False})
        self.assertEqual([r["id"] for r in asc_qty], [3, 1, 2, 4])
        desc_qty = sort_rows_for(rows, key_map, {"col": "qty", "desc": True})
        self.assertEqual([r["id"] for r in desc_qty], [1, 3, 2, 4])
        # toggle_sort: new column ascending, repeat flips, switch resets
        states: dict = {}
        st = toggle_sort(states, "items", "cost")
        self.assertEqual(st, {"col": "cost", "desc": False})
        self.assertEqual(toggle_sort(states, "items", "cost"), {"col": "cost", "desc": True})
        self.assertEqual(toggle_sort(states, "items", "description"),
                         {"col": "description", "desc": False})
        self.assertEqual(toggle_sort(states, "categories", "margin"),
                         {"col": "margin", "desc": False})
        # value helpers
        self.assertEqual(fmt_money("2.5"), "2.50")
        self.assertEqual(fmt_money(None), "")
        self.assertEqual(fmt_num("3.0"), "3")
        self.assertEqual(row_val({"a": 1}, "a", 9), 1)
        self.assertEqual(row_val({"a": 1}, "b", 9), 9)
        self.assertEqual(row_val({"a": None}, "a", 9), None)



class UiEnhancementTests(PortTestCase):
    def test_status_pills_copy_and_toast_feedback(self):
        from suiteqt.widgets import StatusPillDelegate
        from PySide6.QtWidgets import QHeaderView
        win = self.make_window()
        win.show()
        win.show_items()
        win.refresh_items("")
        self.assertEqual(win.items_model.rowCount(), 5)
        cols = win._items_columns
        active_idx = next(i for i, c in enumerate(cols) if c.key == "active")
        self.assertEqual(cols[active_idx].label, "Status")
        self.assertIsInstance(win.items_table.itemDelegateForColumn(active_idx),
                              StatusPillDelegate)
        model_row = win.items_model.row_at(0)
        self.assertIn(
            win.items_model.data(win.items_model.index(0, active_idx),
                                 Qt.ItemDataRole.DisplayRole),
            {"Active", "Inactive"})
        self.assertTrue(hasattr(win.items_table, "_suite_copy_shortcut"))
        header = win.items_table.horizontalHeader()
        for idx in range(len(cols)):
            self.assertEqual(header.sectionResizeMode(idx),
                             QHeaderView.ResizeMode.Interactive)
        # inventory screen gets an OK/LOW/OUT status pill column too
        win.show_inventory()
        win.refresh_inventory()
        inv_cols = win._inventory_columns
        status_idx = next(i for i, c in enumerate(inv_cols) if c.key == "status")
        self.assertIsInstance(win.inv_table.itemDelegateForColumn(status_idx),
                              StatusPillDelegate)
        self.assertEqual(win.inv_model.columnCount(), len(inv_cols))
        self.assertIn(inv_cols[status_idx].label, ("Status",))
        # success/error status messages raise non-blocking toasts
        win.set_status("Item saved: Test Alpha")
        self.assertEqual(win._suite_toast_label.text(), "Item saved: Test Alpha")
        self.assertFalse(win._suite_toast_label.isHidden())
        win.set_status("*** DELETE FAILED: boom ***")
        self.assertEqual(win._suite_toast_label.text(), "*** DELETE FAILED: boom ***")
        # navigation status messages do not create a toast
        win._suite_toast_label.hide()
        win.set_status("Select an item row first.")
        self.assertTrue(win._suite_toast_label.isHidden())



    def test_deleted_cart_item_does_not_break_totals(self):
        win, direct = self.make_pair()
        win.show_register()
        win.code_edit.setText(ALPHA)
        win.qty_edit.setText("1")
        self.assertIsNotNone(win.ring_item())
        self.assertTrue(win.db.delete_item(ALPHA))
        win._update_totals()  # must not raise on a removed item
        lines = [win.sale_list.item(i).text()
                 for i in range(win.sale_list.count())]
        self.assertTrue(any("removed" in line for line in lines), lines)
        self.assertIn("$0.00", win.gross_label.text())



    def test_items_search_shortcuts_esc_clear_and_window_state(self):
        from PySide6.QtTest import QTest
        win, direct = self.make_pair()
        win.show_items()
        self.assertIn("search", win._suite_shortcuts)
        self.assertIn("refresh", win._suite_shortcuts)
        win.search_edit.setText("definitely-no-such-item")
        self.assertEqual(win.items_count_label.text().strip() != "", True)
        QTest.keyClick(win.search_edit, Qt.Key.Key_Escape)
        self.assertEqual(win.search_edit.text(), "")
        win._suite_shortcuts["refresh"].activated.emit()
        self.assertIsNotNone(win._window_state)



    def test_help_diagnostics_dialog(self):
        win, direct = self.make_pair()
        win.show_help()
        text = win._diagnostics_text()
        self.assertIn("CoPOS Simulator", text)
        self.assertIn("Database:", text)
        dlg = win.show_diagnostics()
        self.assertTrue(dlg.isVisible())
        self.assertIn("CoPOS Simulator", dlg.text())
        dlg.close()


class BulkItemsMultiSelectTests(PortTestCase):
    def test_items_multi_select_export_and_delete(self):
        from PySide6.QtCore import QItemSelectionModel
        win = self.make_window()
        win.show_items()
        idxs = [win.items_model.index_of_key(code)
                for code in (ALPHA, BETA, BULK)]
        self.assertTrue(all(i >= 0 for i in idxs))
        sel = win.items_table.selectionModel()
        sel.clearSelection()
        flags = (QItemSelectionModel.SelectionFlag.Select
                 | QItemSelectionModel.SelectionFlag.Rows)
        for row in idxs:
            sel.select(win.items_model.index(row, 0), flags)
        APP.processEvents()
        self.assertEqual(set(win._selected_item_codes()), {ALPHA, BETA, BULK})
        path = self.path("selected-items.csv")
        self.assertEqual(win.export_selected_items_to(path), 3)
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("Exported 3 selected item(s)", win.status_text)
        # bulk delete confirms once then removes every selected item
        prompts = []
        win.confirm_fn = lambda title, text: (prompts.append((title, text)), True)[1]
        win._delete_selected_item()
        self.assertEqual(len(prompts), 1)
        self.assertIn("Delete 3 selected items?", prompts[0][1])
        self.assertEqual(win._selected_item_codes(), [])
        self.assertIsNone(win.db.get_item(ALPHA))
        self.assertIsNone(win.db.get_item(BETA))
        self.assertIsNotNone(win.db.get_item(SALE_ITEM))
        self.assertIn("Deleted 3 selected item(s).", win.status_text)

    def test_items_multi_select_delete_cancel_and_context_actions(self):
        win = self.make_window()
        win.show_items()
        idxs = [win.items_model.index_of_key(code) for code in (ALPHA, BETA)]
        sel = win.items_table.selectionModel()
        flags = (sel.SelectionFlag.Select | sel.SelectionFlag.Rows)
        for row in idxs:
            sel.select(win.items_model.index(row, 0), flags)
        APP.processEvents()
        labels = [item[0] for item in win._items_context_actions()]
        self.assertIn("Delete selected", labels)
        self.assertIn("Export selected as CSV…", labels)
        win.confirm_fn = lambda title, text: False
        win._delete_selected_item()
        self.assertIsNotNone(win.db.get_item(ALPHA))
        self.assertIsNotNone(win.db.get_item(BETA))


if __name__ == "__main__":
    unittest.main()
