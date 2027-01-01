"""CoPOS tab-delimited file codecs (clean-room, based on CoPOS's published specs).

Supported layouts
-----------------
* Item file          ITEMS###.TXT  (74-column CoPOS Item Template / generic export)
* Item categories    ITMCAT.TXT    (5 columns)
* Pricing file       IPTMP###.TXT  (7 columns)
* Sale file          SA######.TXT  (9 columns)
* Movement report                   (18 columns, CoPOS 6.8 / Item Movement template)
* Inventory count    INYYYYMM.TXT   (header-detected count export / CoSAT worksheet)
* Location file                     (Location Code, Description, Linear Feet)
* Transaction log    txMMDDYY.TXT   (S H / S L / R H / R L records, May 2021 spec)
* Vendor catalog                    (SKU, Brand, ..., UPC, ..., MSRP)

All readers tolerate the Excel-template preamble rows, a header row, or a
headerless positional file.  All writers emit tab-delimited text with a
header row so the format is self-describing.
"""

from __future__ import annotations

import os
import re

# ---------------------------------------------------------------------------
# Item template: 74 columns in CoPOS order
# ---------------------------------------------------------------------------
ITEM_COLUMNS = [
    ("code", "UPC/PLU"),
    ("description", "Description"),
    ("department", "Department #"),
    ("category_code", "Item Category Code"),
    ("brand_code", "Brand Code"),
    ("vendor_code", "Vendor Code"),
    ("vendor_sku", "Vendor Code # (SKU)"),
    ("unit_cost", "Unit Cost"),
    ("margin", "Margin"),
    ("unit_srp", "Unit SRP"),
    ("case_cost", "Case Cost"),
    ("case_retail", "Case Retail"),
    ("qty_case", "Qty/Case"),
    ("break_pack", "Break Pack (Enter # of Singles/ Pack)"),
    ("single_item_price", "Single Item Price"),
    ("member_price", "Member Only Price"),
    ("pack_size", "Pack Size"),
    ("item_units", "Item Units"),
    ("food_item", "Food Item (Y/N)"),
    ("random_weight", "Random Wt Pricing (Y/N)"),
    ("ebt_eligible", "EBT Eligible (Y/N)"),
    ("discountable", "Discountable (Y/N)"),
    ("taxable", "Taxable (Y/N)"),
    ("shelf_tags", "Shelf Tags (Y/N)"),
    ("receipt_desc", "Desc for Receipt"),
    ("location", "Location"),
    ("hotlist", "Hotlist Inclusion (Y/N)"),
    ("bottle_deposit", "Bottle Deposit Amount"),
    ("tare_weight", "Default Tare Wt"),
    ("expiry_days", "Default # Expiration Days"),
    ("keyword1", "Keyword"),
    ("keyword2", "Keyword"),
    ("keyword3", "Keyword"),
    ("keyword4", "Keyword"),
    ("keyword5", "Keyword"),
    ("keyword6", "Keyword"),
    ("keyword7", "Keyword"),
    ("shelf_tag_status", "Shelf Tag Status"),
    ("green_local", "Green Info - Local (Y/N)"),
    ("green_regional", "Green Info - Regional (Y/N)"),
    ("green_organic", "Green Info - Organic (Y/N)"),
    ("green_free_range", "Green Info - Free Range (Y/N)"),
    ("green_fair_trade", "Green Info - Fair Trade (Y/N)"),
    ("green_p6", "Green Info P6 Standards (Y/N)"),
    ("green_independent", "Green Info - Independent (Y/N)"),
    ("green_non_gmo", "Green Info Non-GMO (Y/N)"),
    ("basics", "Basics (Y/N)"),
    ("custom", "Custom (Y/N)"),
    ("qty_received", "Quantity Received"),
    ("sale_price", "Sale Unit Price"),
    ("sale_cost", "Sale Unit Cost"),
    ("sale_starts", "Starts On"),
    ("sale_ends", "Ends On"),
    ("sale_with_member_disc", "Use Sale Price With Member Discounts"),
    ("sale_members_only", "Restrict Sale to Members Only (Y/N)"),
    ("flyer_type", "Flyer Type"),
    ("member_sale_price", "Member Only Sale Unit Price"),
    ("member_sale_starts", "Date Member Only Sale Starts"),
    ("member_sale_ends", "Date Member Only Sale Ends"),
    ("member_sale_with_disc", "Use Member Only Sale with Member Discounts"),
    ("qty_on_hand", "Inventory QOH"),
    ("reorder_level", "Inventory Re-Order Level"),
    ("ideal_level", "Inventory Ideal Level"),
    ("out_of_stock", "Out of Stock"),
    ("age_minimum", "Age Minimum (Y/N)"),
    ("active", "Active (Y/N)"),
    ("date_added", "Date Added"),
    ("date_last_sold", "Date Last Sold"),
    ("sales_6mo", "$Sales for Last 6 Months"),
    ("alt_code", "Alternate Item Code"),
    ("signage_text", "Signage Text"),
    ("old_code", "Old Item Code (Only Use when changing the Item Code)"),
    ("item_int", "Item Int# (CoPOS Internal Use Only)"),
    ("allergen_string", "Allergen String (CoPOS Internal Use Only)"),
]
ITEM_KEYS = [k for k, _ in ITEM_COLUMNS]
ITEM_LABELS = [l for _, l in ITEM_COLUMNS]

CATEGORY_COLUMNS = [
    ("code", "Category Code"),
    ("description", "Description"),
    ("food_item", "Food Item"),
    ("random_weight", "Random Weight"),
    ("margin", "Category Default Margin"),
]

PRICING_COLUMNS = [
    ("code", "UPC/PLU"),
    ("description", "Description"),
    ("unit_cost", "Unit Cost"),
    ("unit_srp", "Unit SRP"),
    ("qty_case", "Qty/Case"),
    ("case_cost", "Case Cost"),
    ("case_retail", "Case Retail"),
]

SALE_FILE_COLUMNS = [
    ("code", "UPC/PLU"),
    ("vendor_sku", "Vendor Code (SKU)"),
    ("description", "Item Description"),
    ("qty_case", "Qty/Case"),
    ("starts_on", "Start Date"),
    ("ends_on", "End Date"),
    ("sale_cost", "Sale Cost (CS/EA)"),
    ("sale_unit", "CS/EA"),
    ("sale_price", "Sale Unit Price"),
]

MOVEMENT_COLUMNS = [
    ("code", "Item Code"),
    ("description", "Description"),
    ("department", "Department"),
    ("category", "Category"),
    ("brand", "Brand"),
    ("vendor", "Vendor"),
    ("cost", "Cost"),
    ("srp", "SRP"),
    ("cogs", "COGS"),
    ("gross_profit", "Gross Profit"),
    ("achieved_margin", "Achieved Margin"),
    ("applied_margin", "Applied Margin"),
    ("date_added", "Date Added"),
    ("date_last_sold", "Date Last Sold"),
    ("sold_6mo", "Sold last 6 months"),
    ("sold_3mo", "Sold Last 3 months"),
    ("sold_30d", "Sold last 30 days"),
    ("inactive", "Inactive"),
]

DAILY_MOVEMENT_COLUMNS = [
    ("code", "Item Code"),
    ("description", "Item Description"),
    ("brand", "Brand"),
    ("pack_size", "Pack Size"),
    ("vendor_code", "Vendor Code"),
    ("vendor_sku", "Vendor SKU"),
    ("category_code", "Category Code"),
    ("department", "Department"),
    ("item_location", "Item Location"),
    ("current_unit_srp", "Current Unit SRP"),
    ("current_unit_cost", "Current Unit Cost"),
    ("applied_margin", "Applied Margin"),
    ("avg_srp", "Avg SRP"),
    ("avg_cost", "Avg Cost"),
    ("qty_sold", "Qty Sold"),
    ("qty_sold_on_sale", "Qty Sold (While On Sale)"),
    ("total_srp", "Total SRP"),
    ("total_cogs", "Total COGS"),
    ("gross_profit", "Gross Profit"),
    ("gross_profit_regular", "Gross Profit (Regular)"),
    ("gross_profit_on_sale", "Gross Profit (On Sale)"),
    ("achieved_margin", "Achieved Margin"),
    ("member_avg_srp", "Member Avg SRP"),
    ("member_qty_sold", "Member Qty Sold"),
    ("member_total_srp", "Member Total SRP"),
    ("member_total_cogs", "Member Total COGS"),
    ("member_gross_profit", "Member Gross Profit"),
    ("member_achieved_margin", "Member Achieved Margin"),
    ("non_member_avg_srp", "Non-Member Avg SRP"),
    ("non_member_qty_sold", "Non-Member Qty Sold"),
    ("non_member_total_srp", "Non-Member Total SRP"),
    ("non_member_total_cogs", "Non-Member Total COGS"),
    ("non_member_gross_profit", "Non-Member Gross Profit"),
    ("non_member_achieved_margin", "Non-Member Achieved Margin"),
    ("last_sold_on", "Last Sold On"),
    ("gen_sale_price", "Gen Sale Price"),
    ("gen_sale_starts", "Gen Sale Starts"),
    ("gen_sale_ends", "Gen Sale Ends"),
    ("mo_sale_price", "M/O Sale Price"),
    ("mo_sale_starts", "M/O Sale Starts"),
    ("mo_sale_ends", "M/O Sale Ends"),
    ("qty_low", "Qty Low"),
    ("qty_spoiled", "Qty Spoiled"),
    ("qty_case", "Qty/Case"),
]

LOCATION_COLUMNS = [
    ("code", "Location Code"),
    ("description", "Description"),
    ("linear_feet", "Linear Feet"),
]

COUNT_COLUMNS = [
    ("code", "Item Code"),
    ("quantity", "Quantity"),
    ("break_pack", "Break Pack"),
    ("description", "Description"),
    ("brand", "Brand"),
    ("location", "Location"),
    ("department", "Department"),
    ("category", "Category"),
]

CATALOG_COLUMNS = [
    ("sku", "SKU"),
    ("brand", "Brand"),
    ("description", "Item Description"),
    ("pack", "Pack"),
    ("size", "Size"),
    ("upc", "UPC"),
    ("department", "Department"),
    ("copos_category", "CoPOS Category"),
    ("vendor_category", "Vendor's Category"),
    ("unit_cost", "Unit Cost"),
    ("msrp", "MSRP"),
]

# ---------------------------------------------------------------------------
# Transaction Log (TLOG) field names, 1-based field numbers from the spec.
# Position 0 is the transaction type (S/R), 1 is the record indicator (H/L).
# ---------------------------------------------------------------------------
TLOG_SALE_HEADER = [
    "txn_type", "record_type", "sale_date", "sale_no", "gross_sale", "voided",
    "total_discount", "basic_member_discount", "worker_member_discount",
    "senior_discount", "employee_discount", "other_discount", "total_coupons",
    "manufacturer_coupons", "store_coupons", "total_sale", "sales_tax_total",
    "sales_tax_high", "sales_tax_low", "net_sale", "taxable_sales",
    "taxable_high", "taxable_low", "cash_paid_in", "cash_back", "check_paid_in",
    "credit_card_paid_in", "gift_cert_paid_in", "ebt_paid_in", "fees_paid_in",
    "charged_to_iou", "sale_time", "items_in_sale", "seconds_to_ring",
    "register_session", "cashier", "register_no", "member_no", "member_internal",
    "check_no", "gift_cert_purchased", "deposits_paid_in", "deposits_paid_out",
    "credit_card_code", "credit_card_internal", "amount_charged_cc",
    "non_member_surcharge", "iou_paid", "iou_written_off", "iou_credit",
    "pct_basic_member_discount", "pct_senior_discount", "pct_worker_discount",
    "pct_employee_discount", "pct_other_discount", "reserved_56",
    "uncollected_sales_tax", "total_if_tax_collected", "total_if_low_tax",
    "total_if_high_tax", "tax_exempt_entity", "iou_repaid", "iou_repaid_pointer",
    "equity_paid_in", "equity_paid_date", "reserved_66", "base_payment",
    "repeating_fee", "equity_segment", "non_equity_segment", "member_join_flag",
    "member_join_cashier", "savings_on_sale_items", "special_order_deposit_used",
    "customer_internal", "special_ordered_items", "cogs", "gross_profit",
    "void_flag", "voided_by", "special_order_deposit_later", "zip_code",
    "periodic_discount", "periodic_discount_type", "donated_discount",
    "donated_discount_bucket", "wic_paid_in", "wic_coupons", "patronage_accrued",
    "donations_paid", "special_order_balance_used",
    "special_order_deposit_collected", "special_order_deposit_returned",
    "bag_charges", "rerun_from_void", "paper_gift_cert_code", "import_flag",
    "consignee_reimburse", "attached_member_internal", "variable_day_member_flag",
    "fixed_one_time_discount", "storewide_coupon", "storewide_coupon_type",
    "delivery_charge",
]

TLOG_SALE_LINE = [
    "txn_type", "record_type", "sale_date", "sale_no", "item_code",
    "item_internal", "units_of_sale", "department", "category_code",
    "category_internal", "food_item", "random_weight", "base_price",
    "price_used", "sale_indicator", "qty_sold", "extension", "sales_tax",
    "low_rate_tax_ind", "item_coupon_amount", "coupon_type",
    "variable_coupon_amount", "special_order_no", "special_order_items_received",
    "special_order_contract_price", "cogs", "gross_profit", "price_override",
    "price_increment", "bottle_deposit_increment", "wic_coupon_amount",
    "qty_pack", "singles_price", "line_discount_suppression",
    "sales_tax_adjustment", "price_overwritten_units",
]

TLOG_RETURN_HEADER = [
    "txn_type", "record_type", "return_date", "return_no", "gross_return",
    "total_return", "sales_tax_total", "sales_tax_high", "sales_tax_low",
    "net_return", "register_no", "return_time", "cashier", "returned_items",
    "basic_member_discount", "senior_discount", "worker_discount",
    "employee_discount", "other_discount", "member_no", "member_internal",
    "return_method_code", "credit_card_code", "credit_card_internal",
    "non_member_surcharge", "total_bottle_deposits", "pct_total_discount",
    "pct_senior_discount", "pct_worker_discount", "pct_employee_discount",
    "store_credit_pointer", "non_member_name", "non_member_phone",
    "return_method_unused", "tax_exempt_member", "taxable_returns_total",
    "taxable_returns_high", "taxable_returns_low", "customer_internal",
    "consignor_payout",
]

TLOG_RETURN_LINE = [
    "txn_type", "record_type", "return_date", "return_no", "item_code",
    "item_internal", "item_units", "department", "category_code",
    "category_internal", "food_item", "random_weight", "price_used",
    "sale_indicator", "qty_returned", "extension", "sales_tax", "item_bad",
    "gross_return", "bottle_deposits", "cogs", "random_weight_uom",
]

TLOG_LAYOUTS = {
    ("S", "H"): TLOG_SALE_HEADER,
    ("S", "L"): TLOG_SALE_LINE,
    ("R", "H"): TLOG_RETURN_HEADER,
    ("R", "L"): TLOG_RETURN_LINE,
}

TLOG_WIDTHS = {"S H": 104, "S L": 36, "R H": 40, "R L": 22}


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------
def _norm_label(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _split_tsv_line(line: str) -> list[str]:
    return [c.strip() for c in line.rstrip("\r\n").split("\t")]


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        return fh.read()


def _cell_row(row: list[str], width: int) -> list[str]:
    row = list(row)
    if len(row) < width:
        row += [""] * (width - len(row))
    return row[:width]


def _header_lookup(spec: list[tuple[str, str]]) -> dict[str, str]:
    """Map normalized label -> key.  Duplicate labels (Keyword) are handled
    separately by the positional fallback for the seven keyword columns."""
    out: dict[str, str] = {}
    for key, label in spec:
        out.setdefault(_norm_label(label), key)
    return out


def parse_table_text(text: str, spec: list[tuple[str, str]], *, max_header_scan: int = 12) -> list[dict]:
    """Parse a CoPOS tab-delimited table that may have preamble + header rows.

    Detection order:
      1. Find a row whose first cell matches the spec's first label (after
         normalization) -> use header mapping (falling back to positional for
         duplicate labels such as the seven ``Keyword`` columns).
      2. Otherwise parse positionally, skipping obvious preamble rows before
         the first data row.
    """
    keys = [k for k, _ in spec]
    labels_norm = [_norm_label(l) for _, l in spec]
    header_map = _header_lookup(spec)
    first_label = labels_norm[0]
    width = len(keys)
    lines = text.splitlines()
    header_idx = None
    for i, line in enumerate(lines[:max_header_scan]):
        cells = _split_tsv_line(line)
        if not cells:
            continue
        if _norm_label(cells[0]) == first_label:
            header_idx = i
            break
    out: list[dict] = []
    if header_idx is not None:
        header_cells = [_norm_label(c) for c in _split_tsv_line(lines[header_idx])]
        # positional key per column, overridden by header names when unique
        col_keys: list[str] = []
        used: dict[str, int] = {}
        for col, cell in enumerate(header_cells):
            key = header_map.get(cell)
            if key is not None:
                # Duplicate "Keyword" columns: advance to keyword1..keyword7
                if key == "keyword1" or key.startswith("keyword"):
                    base = "keyword"
                    idx = used.get(base, 0) + 1
                    if idx <= 7 and idx - 1 < width and keys[idx + 29].startswith("keyword"):
                        key = keys[idx + 29]
                    used[base] = idx
            elif col < width:
                key = keys[col]
            else:
                key = None
            col_keys.append(key)
        for line in lines[header_idx + 1:]:
            if not line.strip():
                continue
            cells = _split_tsv_line(line)
            if not any(c for c in cells):
                continue
            row = {k: "" for k in keys}
            for col, cell in enumerate(cells):
                key = col_keys[col] if col < len(col_keys) else (keys[col] if col < width else None)
                if key and key in row:
                    row[key] = cell
            # rows with nothing meaningful (e.g. stray preamble after header)
            if not any(row.values()):
                continue
            out.append(row)
        return out
    # positional fallback
    data_started = False
    for line in lines:
        if not line.strip():
            continue
        cells = _split_tsv_line(line)
        if not any(c for c in cells):
            continue
        if not data_started:
            non_empty = [c for c in cells if c]
            first = cells[0].lower() if cells else ""
            if len(non_empty) <= 2 and (first.startswith("copos") or "template" in first
                                        or "import" in first or "worksheet" in first):
                continue
            if len(non_empty) <= 2 and not re.search(r"\d", cells[0]):
                continue
            data_started = True
        row = {k: "" for k in keys}
        cells = _cell_row(cells, width)
        for key, cell in zip(keys, cells):
            row[key] = cell
        out.append(row)
    return out


def parse_table_file(path: str, spec: list[tuple[str, str]]) -> list[dict]:
    return parse_table_text(_read_text(path), spec)


def sanitize_cell(value) -> str:
    if value is None:
        return ""
    s = str(value)
    s = s.replace("\t", " ").replace("\r", " ").replace("\n", " ")
    return s.strip()


def write_table_text(spec: list[tuple[str, str]], rows: list[dict], *,
                     preamble: list[str] | None = None,
                     header: bool = True) -> str:
    keys = [k for k, _ in spec]
    lines: list[str] = []
    if preamble:
        lines.extend(preamble)
    if header:
        lines.append("\t".join(l for _, l in spec))
    for row in rows:
        lines.append("\t".join(sanitize_cell(row.get(k, "")) for k in keys))
    return "\n".join(lines) + "\n"


def write_table_file(path: str, spec: list[tuple[str, str]], rows: list[dict], **kw) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(write_table_text(spec, rows, **kw))


def item_preamble() -> list[str]:
    return [
        "CoPOS Item File (tab-delimited) - generated by copos-bridge",
        "Load with CoPOS option 4.1 (ITEMS###.TXT) or option 8.1 / 8.8.8 for cost and price updates.",
        "Columns follow the CoPOS Item Template layout; blank optional columns are left untouched.",
    ]


def category_preamble() -> list[str]:
    return [
        "CoPOS Item Category File (tab-delimited) - generated by copos-bridge",
        "Load with CoPOS option 4.2 as ITMCAT.TXT; matching category codes are overwritten.",
    ]


def pricing_preamble() -> list[str]:
    return [
        "CoPOS Price Change File (tab-delimited) - generated by copos-bridge",
        "Load with CoPOS option 8.9.9 (Process Price Change Files) as IPTMP###.TXT.",
    ]


def sale_file_preamble() -> list[str]:
    return [
        "CoPOS Sale File (tab-delimited) - generated by copos-bridge",
        "Load with CoPOS option 8.9.8 (Process CoPOS Sales Files) as SA######.TXT.",
    ]


# ---------------------------------------------------------------------------
# High-level typed readers
# ---------------------------------------------------------------------------
def _to_float(v) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace("$", "").replace(",", "")
    if s == "" or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_category_text(text: str) -> list[dict]:
    rows = parse_table_text(text, CATEGORY_COLUMNS)
    out = []
    for r in rows:
        if not r.get("code") and not r.get("description"):
            continue
        out.append({
            "code": r["code"].strip(),
            "description": r["description"].strip(),
            "food_item": r["food_item"].strip(),
            "random_weight": r["random_weight"].strip(),
            "margin": _to_float(r["margin"]),
        })
    return out


def parse_pricing_text(text: str) -> list[dict]:
    rows = parse_table_text(text, PRICING_COLUMNS)
    out = []
    for r in rows:
        if not r.get("code"):
            continue
        out.append({
            "code": r["code"].strip(),
            "description": r["description"].strip(),
            "unit_cost": _to_float(r["unit_cost"]),
            "unit_srp": _to_float(r["unit_srp"]),
            "qty_case": _to_float(r["qty_case"]),
            "case_cost": _to_float(r["case_cost"]),
            "case_retail": _to_float(r["case_retail"]),
        })
    return out


def parse_sale_file_text(text: str) -> list[dict]:
    rows = parse_table_text(text, SALE_FILE_COLUMNS)
    out = []
    for r in rows:
        if not r.get("code") and not r.get("description"):
            continue
        out.append({
            "code": r["code"].strip(),
            "vendor_sku": r["vendor_sku"].strip(),
            "description": r["description"].strip(),
            "qty_case": _to_float(r["qty_case"]),
            "starts_on": r["starts_on"].strip(),
            "ends_on": r["ends_on"].strip(),
            "sale_cost": _to_float(r["sale_cost"]),
            "sale_unit": r["sale_unit"].strip(),
            "sale_price": _to_float(r["sale_price"]),
        })
    return out


def parse_movement_text(text: str) -> list[dict]:
    rows = parse_table_text(text, MOVEMENT_COLUMNS, max_header_scan=16)
    out = []
    for r in rows:
        if not r.get("code"):
            continue
        out.append({
            "code": r["code"].strip(),
            "description": r["description"].strip(),
            "department": r["department"].strip(),
            "category": r["category"].strip(),
            "brand": r["brand"].strip(),
            "vendor": r["vendor"].strip(),
            "cost": _to_float(r["cost"]),
            "srp": _to_float(r["srp"]),
            "cogs": _to_float(r["cogs"]),
            "gross_profit": _to_float(r["gross_profit"]),
            "achieved_margin": _to_float(r["achieved_margin"]),
            "applied_margin": _to_float(r["applied_margin"]),
            "date_added": r["date_added"].strip(),
            "date_last_sold": r["date_last_sold"].strip(),
            "sold_6mo": _to_float(r["sold_6mo"]),
            "sold_3mo": _to_float(r["sold_3mo"]),
            "sold_30d": _to_float(r["sold_30d"]),
            "inactive": r["inactive"].strip(),
        })
    return out


def parse_locations_text(text: str) -> list[dict]:
    rows = parse_table_text(text, LOCATION_COLUMNS)
    out = []
    for r in rows:
        if not r.get("code"):
            continue
        out.append({
            "code": r["code"].strip(),
            "description": r["description"].strip(),
            "linear_feet": _to_float(r["linear_feet"]),
        })
    return out


_COUNT_ALIASES = {
    "item code": "code", "upc/plu": "code", "upc": "code", "code": "code", "item": "code",
    "quantity": "quantity", "qty": "quantity", "qty on hand": "quantity",
    "quantity on hand": "quantity", "count": "quantity", "qoh": "quantity",
    "break pack": "break_pack", "description": "description", "item description": "description",
    "brand": "brand", "location": "location", "department": "department",
    "department #": "department", "category": "category", "item category": "category",
}


def parse_counts_text(text: str) -> list[dict]:
    """Inventory count exports (INYYYYMM.TXT) and CoSAT worksheets.

    CoPOS does not publish a fixed column list for the count export; the manual
    only fixes the tab-delimited file name.  This reader detects a header row
    (whichever of code/qty/description columns are present) and falls back to
    ``Code, Description, Quantity`` positional layout.
    """
    lines = text.splitlines()
    header_idx = None
    col_map: dict[int, str] = {}
    for i, line in enumerate(lines[:15]):
        cells = [_norm_label(c) for c in _split_tsv_line(line)]
        mapped = {}
        for col, cell in enumerate(cells):
            if cell in _COUNT_ALIASES:
                mapped[col] = _COUNT_ALIASES[cell]
        if "code" in mapped.values() or "quantity" in mapped.values():
            header_idx = i
            col_map = mapped
            break
    out = []
    if header_idx is not None:
        for line in lines[header_idx + 1:]:
            if not line.strip():
                continue
            cells = _split_tsv_line(line)
            if not any(cells):
                continue
            row = {}
            for col, key in col_map.items():
                if col < len(cells):
                    row[key] = cells[col]
            if not row.get("code"):
                continue
            out.append({
                "code": row.get("code", "").strip(),
                "description": row.get("description", "").strip(),
                "quantity": _to_float(row.get("quantity")) or 0.0,
                "break_pack": row.get("break_pack", "").strip(),
                "brand": row.get("brand", "").strip(),
                "location": row.get("location", "").strip(),
                "department": row.get("department", "").strip(),
                "category": row.get("category", "").strip(),
            })
    else:
        # CoSAT worksheet positional fallback (Code, Quantity, Break Pack, Description, Brand, Location)
        data_started = False
        for line in lines:
            if not line.strip():
                continue
            cells = _split_tsv_line(line)
            if not data_started:
                if cells[0] and not re.search(r"\d", cells[0]):
                    continue
                data_started = True
            if not cells or not cells[0]:
                continue
            cells = _cell_row(cells, 6)
            out.append({
                "code": cells[0], "quantity": _to_float(cells[1]) or 0.0,
                "break_pack": cells[2], "description": cells[3], "brand": cells[4],
                "location": cells[5], "department": "", "category": "",
            })
    return out


def parse_catalog_text(text: str) -> list[dict]:
    rows = parse_table_text(text, CATALOG_COLUMNS)
    out = []
    for r in rows:
        if not r.get("upc") and not r.get("sku"):
            continue
        out.append({
            "sku": r["sku"].strip(), "brand": r["brand"].strip(),
            "description": r["description"].strip(), "pack": r["pack"].strip(),
            "size": r["size"].strip(), "upc": r["upc"].strip(),
            "department": r["department"].strip(),
            "copos_category": r["copos_category"].strip(),
            "vendor_category": r["vendor_category"].strip(),
            "unit_cost": _to_float(r["unit_cost"]), "msrp": _to_float(r["msrp"]),
        })
    return out


# ---------------------------------------------------------------------------
# TLOG (transaction log)
# ---------------------------------------------------------------------------
def parse_tlog_text(text: str) -> list[dict]:
    """Parse txMMDDYY.TXT into ``[{txn_type, header, lines, key}]``.

    Each record is grouped with the most recent matching header record (same
    type, date and document number).  Unknown/ragged lines are kept with a
    ``_error`` marker rather than crashing the whole import.
    """
    txns: list[dict] = []
    current: dict | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        cells = [c.strip() for c in line.rstrip("\r\n").split("\t")]
        if len(cells) < 2 or cells[0] not in ("S", "R") or cells[1] not in ("H", "L"):
            # Not a TLOG record; ignore blank/garbage rows but record count
            continue
        ttype, rec = cells[0], cells[1]
        names = TLOG_LAYOUTS[(ttype, rec)]
        width = len(names)
        padded = cells + [""] * max(0, width - len(cells))
        rec_dict = {name: padded[i] if i < len(padded) else "" for i, name in enumerate(names)}
        rec_dict["_raw_fields"] = len(cells)
        rec_dict["_line"] = lineno
        if rec == "H":
            current = {"txn_type": ttype, "header": rec_dict, "lines": []}
            txns.append(current)
        else:
            if current is None or current["txn_type"] != ttype:
                # orphan line - create a synthetic header-less txn so data isn't lost
                current = {"txn_type": ttype, "header": None, "lines": [], "_orphan": True}
                txns.append(current)
            current["lines"].append(rec_dict)
    return txns


def parse_tlog_file(path: str) -> list[dict]:
    return parse_tlog_text(_read_text(path))


def format_tlog_records(txns: list[dict]) -> list[list[str]]:
    """Turn parsed/synthetic txn dicts into ordered field lists per record."""
    out: list[list[str]] = []
    for txn in txns:
        ttype = txn.get("txn_type") or txn.get("header", {}).get("txn_type", "S")
        header = txn.get("header") or {}
        hnames = TLOG_LAYOUTS[(ttype, "H")]
        hrow = [sanitize_cell(header.get(n, "")) for n in hnames]
        hrow[0], hrow[1] = ttype, "H"
        out.append(hrow)
        lnames = TLOG_LAYOUTS[(ttype, "L")]
        for line in txn.get("lines", []):
            lrow = [sanitize_cell(line.get(n, "")) for n in lnames]
            lrow[0], lrow[1] = ttype, "L"
            out.append(lrow)
    return out


def tlog_text(txns: list[dict]) -> str:
    return "\n".join("\t".join(r) for r in format_tlog_records(txns)) + "\n"


def write_tlog_file(path: str, txns: list[dict]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(tlog_text(txns))


# ---------------------------------------------------------------------------
# Sniffing file kinds
# ---------------------------------------------------------------------------
FILENAME_PATTERNS = [
    (re.compile(r"^tx\d{6}\.(txt|tsv)$", re.I), "tlog"),
    (re.compile(r"^items\d*\.(txt|tsv)$", re.I), "items"),
    (re.compile(r"^itmcat\w*\.(txt|tsv)$", re.I), "categories"),
    (re.compile(r"^iptmp\w*\.(txt|tsv)$", re.I), "pricing"),
    (re.compile(r"^sa[0-9a-z]{6}\.(txt|tsv)$", re.I), "sale_file"),
    (re.compile(r"^in\d{6}\.(txt|tsv)$", re.I), "counts"),
]


def detect_kind(path: str) -> str:
    """Best-effort classification of a CoPOS-style file."""
    base = os.path.basename(path)
    low = base.lower()
    if low.endswith(".xlsx") or low.endswith(".xlsm"):
        return "xlsx_items"
    if low.endswith(".xls"):
        return "xls_items"
    for pattern, kind in FILENAME_PATTERNS:
        if pattern.match(base):
            return kind
    try:
        text = _read_text(path)
    except OSError:
        return "unknown"
    lines = [ln for ln in text.splitlines() if ln.strip()][:20]
    # TLOG check on first data record
    for ln in lines:
        cells = _split_tsv_line(ln)
        if len(cells) >= 20 and cells[0] in ("S", "R") and cells[1] in ("H", "L"):
            return "tlog"
    for ln in lines:
        cells = [_norm_label(c) for c in _split_tsv_line(ln)]
        if not cells:
            continue
        cset = set(cells)
        if "item code" in cells[0:1] and ("sold last 6 months" in cset or "item movement" in cells[0]):
            return "movement"
        if "sold last 6 months" in cset or "achieved margin" in cset:
            return "movement"
        if "category code" in cells[0:1] or (cells and cells[0] == "category code"):
            return "categories"
        if cells and cells[0] == "upc/plu":
            # Check item template first: it also carries Sale Unit Price /
            # Starts On / Ends On columns for item-level sales.
            if "item category code" in cset or "department #" in cset:
                return "items"
            if "start date" in cset or ("sale unit price" in cset and "qty/case" in cset):
                return "sale_file"
            if "unit cost" in cset and "unit srp" in cset:
                return "pricing"
            if "description" in cset:
                return "items"
            # 7-column pricing header with UPC/PLU + Description
            if "unit cost" in cset:
                return "pricing"
        if cells and cells[0] == "sku" and "upc" in cset and "msrp" in cset:
            return "catalog"
        if cells and cells[0] == "location code" and "linear feet" in cset:
            return "location"
        if cells and cells[0] in ("item code", "upc") and "quantity" in cset:
            return "counts"
    return "unknown"
