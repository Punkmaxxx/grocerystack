"""Read CoPOS Item Database (4.1) spreadsheet exports (.xlsx).

CoPOS option ``4.1 Item Database`` can export the item database to a
spreadsheet (``File > Save As > Excel`` style).  The workbook contains:

  * preamble rows (e.g. ``Source....: Item Database (4.1)``,
    ``Created On: Tue Dec 15, 2026 at 10:54 AM``)
  * a header row (77 columns in the 2026 export) — the same 74 item fields as
    the tab-delimited item template plus WIC Status, Country of Origin and
    Inactive
  * one row per item

This module parses it with only the Python standard library (``zipfile`` +
``xml.etree``), streaming rows so large exports import linearly.

Data handling for real CoPOS exports:

* Excel text-prefix apostrophes are stripped from code-like fields
  (``UPC/PLU``, vendor SKU, alternate item code, location) but NOT from
  descriptions / receipt descriptions (real product names like ``'NDUJA``).
* Excel serial dates (e.g. ``45521``) in date columns are converted to ISO
  ``YYYY-MM-DD``; already-formatted dates pass through.
* Dirty/deliberate store values are preserved: ``Taxable`` values like
  ``Y1``/``Y2``/``Y3``, ``Random Wt`` anomalies like ``UNFI``, shelf-tag
  blanks, and blank QOH values (stored as NULL, not zero).
* ``Inactive`` is used only as a fallback for a blank ``Active`` flag.
* Unknown/extra columns are reported (ignored rather than failing).
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import xml.etree.ElementTree as ET
import zipfile

from normalize import parse_date_iso, parse_number

NUMERIC_ITEM_FIELDS = {
    "unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
    "single_item_price", "member_price", "bottle_deposit", "tare_weight",
    "expiry_days", "qty_received", "sale_price", "sale_cost", "member_sale_price",
    "qty_on_hand", "reorder_level", "ideal_level", "sales_6mo",
}
DATE_ITEM_FIELDS = {
    "date_added", "date_last_sold", "sale_starts", "sale_ends",
    "member_sale_starts", "member_sale_ends",
}

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

# Fields where a leading Excel apostrophe is a text-prefix marker.
APOSTROPHE_PREFIX_FIELDS = {"code", "vendor_sku", "alt_code", "location"}

# Columns in newer CoPOS exports that the simulator schema does not store.
EXTRA_FIELDS = {"wic_status", "country_of_origin", "inactive"}


def _nh(s: str) -> str:
    """Normalize a header label to a lookup key (lowercase alphanumerics)."""
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


_HEADER_ALIASES: dict[str, list[str]] = {
    "code": ["UPC/PLU", "UPC", "Item Code"],
    "description": ["Description"],
    "department": ["Department #", "Department"],
    "category_code": ["Item Category Code"],
    "brand_code": ["Brand Code"],
    "vendor_code": ["Vendor Code"],
    "vendor_sku": ["Vendor# (SKU)", "Vendor Code # (SKU)", "Vendor SKU"],
    "unit_cost": ["Unit Cost"],
    "margin": ["Margin"],
    "unit_srp": ["Unit SRP"],
    "case_cost": ["Case Cost"],
    "case_retail": ["Case SRP", "Case Retail"],
    "qty_case": ["Qty/Case"],
    "break_pack": ["Break Pack", "Break Pack (Enter # of Singles/ Pack)"],
    "single_item_price": ["Single Item Price"],
    "member_price": ["Member Only Price"],
    "pack_size": ["Pack Size"],
    "item_units": ["Item Units"],
    "food_item": ["Food Flag (Y/N)", "Food Item (Y/N)"],
    "random_weight": ["Random Wt Flag (Y/N)", "Random Wt Pricing (Y/N)"],
    "ebt_eligible": ["EBT Eligible (Y/N)"],
    "discountable": ["Discountable Flag (Y/N)", "Discountable (Y/N)"],
    "taxable": ["Taxable (Y/N)"],
    "shelf_tags": ["Shelf Tags (Y/N)", "Shelf Tags"],
    "receipt_desc": ["Receipt Desc", "Desc for Receipt"],
    "location": ["Location"],
    "hotlist": ["Hotlisted (Y/N)", "Hotlist Inclusion (Y/N)"],
    "bottle_deposit": ["Attached Bottle Deposit", "Bottle Deposit Amount"],
    "tare_weight": ["Def Tare Wt", "Default Tare Wt"],
    "expiry_days": ["Def #Expiration Days", "Default # Expiration Days"],
    "shelf_tag_status": ["Shelf Tag Status"],
    "green_local": ["Local (Y/N)", "Green Info - Local (Y/N)"],
    "green_regional": ["Regional (Y/N)", "Green Info - Regional (Y/N)"],
    "green_organic": ["Organic (Y/N)", "Green Info - Organic (Y/N)"],
    "green_free_range": ["Free Range (Y/N)", "Green Info - Free Range (Y/N)"],
    "green_fair_trade": ["Fair Trade (Y/N)", "Green Info - Fair Trade (Y/N)"],
    "green_p6": ["P6 Cooperative Principles (Y/N)", "Green Info P6 Standards (Y/N)"],
    "green_independent": ["Independent", "Green Info - Independent (Y/N)"],
    "green_non_gmo": ["Non-GMO", "Green Info Non-GMO (Y/N)"],
    "basics": ["Basics", "Basics (Y/N)"],
    "custom": ["Custom Green Field", "Custom (Y/N)"],
    "qty_received": ["Qty Received", "Quantity Received"],
    "sale_price": ["Sale Unit Price"],
    "sale_cost": ["Sale Unit Cost"],
    "sale_starts": ["Date Sale Starts", "Starts On"],
    "sale_ends": ["Date Sale Ends", "Ends On"],
    "sale_with_member_disc": ["Use Sale Price w/ Member Discounts (Y/N)",
                              "Use Sale Price With Member Discounts"],
    "sale_members_only": ["Restricted to Members Only (Y/N)",
                          "Restrict Sale to Members Only (Y/N)"],
    "flyer_type": ["Flyer Type"],
    "member_sale_price": ["Member Only Sale Unit Price"],
    "member_sale_starts": ["Date Member Only Sale Starts"],
    "member_sale_ends": ["Date Member Only Sale Ends"],
    "member_sale_with_disc": ["Use M/O Sale Price w/ Member Discounts (Y/N)",
                             "Use Member Only Sale with Member Discounts"],
    "qty_on_hand": ["Inventory, QOH", "Inventory QOH"],
    "reorder_level": ["Inventory, Reorder Level", "Inventory Re-Order Level"],
    "ideal_level": ["Inventory, Ideal Level"],
    "out_of_stock": ["Out of Stock"],
    "age_minimum": ["Minimum Age (Y/N)", "Age Minimum (Y/N)"],
    "active": ["Active (Y/N)"],
    "date_added": ["Date Added"],
    "date_last_sold": ["Date Last Sold"],
    "sales_6mo": ["Net Sales Last 6 Completed Mos", "$Sales for Last 6 Months"],
    "alt_code": ["Alternate Item Code"],
    "signage_text": ["Signage Text"],
    "old_code": ["Old Item Code", "Old Item Code (Only Use when changing the Item Code)"],
    "item_int": ["Item Int#", "Item Int# (CoPOS Internal Use Only)"],
    "allergen_string": ["Allergen String", "Allergen String (CoPOS Internal Use Only)"],
    # extra/unknown columns from newer exports
    "wic_status": ["WIC Status"],
    "country_of_origin": ["Country of Origin"],
    "inactive": ["Inactive"],
}
for _i in range(1, 8):
    _HEADER_ALIASES[f"keyword{_i}"] = [f"Keyword #{_i}", f"Keyword {_i}"]

HEADER_MAP: dict[str, str] = {}
for _field, _aliases in _HEADER_ALIASES.items():
    for _alias in _aliases:
        HEADER_MAP[_nh(_alias)] = _field


def _col_index(ref: str) -> int:
    m = re.match(r"([A-Z]+)", ref or "A1")
    n = 0
    for ch in m.group(1):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _rich_text(elem) -> str:
    return "".join(t.text or "" for t in elem.iter(NS + "t"))


def _read_shared_strings(z: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    shared: list[str] = []
    with z.open("xl/sharedStrings.xml") as fh:
        for event, elem in ET.iterparse(fh, events=("end",)):
            if elem.tag == NS + "si":
                shared.append(_rich_text(elem))
                elem.clear()
    return shared


def _sheet_targets(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    names = set(z.namelist())
    rels: dict[str, str] = {}
    rel_path = "xl/_rels/workbook.xml.rels"
    if rel_path in names:
        root = ET.fromstring(z.read(rel_path))
        for rel in root:
            rid = rel.attrib.get("Id")
            target = rel.attrib.get("Target", "")
            if rid and target:
                target = target.lstrip("/")
                if not target.startswith("xl/"):
                    target = "xl/" + target
                rels[rid] = target
    out: list[tuple[str, str]] = []
    if "xl/workbook.xml" in names:
        root = ET.fromstring(z.read("xl/workbook.xml"))
        for sh in root.iter(NS + "sheet"):
            name = sh.attrib.get("name", "Sheet")
            rid = sh.attrib.get(REL_NS + "id", "")
            target = rels.get(rid)
            if target and target in names:
                out.append((name, target))
    if not out:
        for n in sorted(names):
            if re.match(r"xl/worksheets/sheet\d+\.xml$", n):
                out.append((os.path.basename(n), n))
    return out


def _iter_sheet_rows(z: zipfile.ZipFile, target: str, shared: list[str]):
    with z.open(target) as fh:
        for event, elem in ET.iterparse(fh, events=("end",)):
            if elem.tag != NS + "row":
                continue
            cells: dict[int, str] = {}
            for c in elem.findall(NS + "c"):
                ref = c.attrib.get("r", "")
                idx = _col_index(ref) if ref else len(cells)
                ctype = c.attrib.get("t")
                v = c.find(NS + "v")
                if ctype == "s" and v is not None and (v.text or "").strip() != "":
                    try:
                        val = shared[int(v.text)]
                    except (ValueError, IndexError):
                        val = ""
                elif ctype == "inlineStr":
                    isel = c.find(NS + "is")
                    val = _rich_text(isel) if isel is not None else ""
                elif ctype == "b" and v is not None:
                    val = "1" if (v.text or "") == "1" else "0"
                elif v is not None:
                    val = v.text or ""
                else:
                    val = ""
                cells[idx] = val
            if cells:
                width = max(cells) + 1
                yield [cells.get(i, "") for i in range(width)]
            else:
                yield []
            elem.clear()


def _clean_value(value) -> str:
    s = "" if value is None else str(value)
    s = s.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = re.sub(r"_x[0-9A-Fa-f]{4}_", " ", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def excel_date_to_iso(value) -> str:
    """Convert an Excel serial (1900 date system) or date string to ISO date."""
    s = _clean_value(value)
    if s.startswith("'"):
        s = s[1:]
    if not s:
        return ""
    try:
        f = float(s)
        # CoPOS's export uses modern serials (~45k); guard against tiny numbers.
        if 20000 <= f <= 90000:
            d = _dt.date(1899, 12, 30) + _dt.timedelta(days=int(f))
            return d.isoformat()
    except ValueError:
        pass
    return parse_date_iso(s)


def _normalize_record(cells: list[str], headers: list[str], field_for_col: dict[int, str]) -> dict:
    """Map one sheet row to simulator item fields (typed, cleaned)."""
    raw = {}
    for idx, key in field_for_col.items():
        raw[key] = _clean_value(cells[idx] if idx < len(cells) else "")

    rec: dict = {}
    for key, value in raw.items():
        if key in EXTRA_FIELDS:
            rec["_" + key] = value
            continue
        if key == "code":
            rec[key] = value[1:] if value.startswith("'") else value
            continue
        if key in APOSTROPHE_PREFIX_FIELDS and value.startswith("'"):
            value = value[1:]
        if key == "item_int":
            s = value.lstrip("'").strip()
            try:
                rec[key] = int(float(s)) if s else None
            except ValueError:
                rec[key] = None
        elif key in DATE_ITEM_FIELDS:
            rec[key] = excel_date_to_iso(value)
        elif key in NUMERIC_ITEM_FIELDS:
            rec[key] = parse_number(value)
        elif key == "active":
            if value:
                rec[key] = value
            else:
                inactive = raw.get("_inactive") or ""
                if inactive:
                    rec[key] = "N" if inactive.strip().upper().startswith("Y") else "Y"
                else:
                    rec[key] = ""
        else:
            rec[key] = value
    # Keep metadata used for logging/fallback but not stored in items.
    for extra in ("_inactive", "_wic_status", "_country_of_origin"):
        rec.pop(extra, None)
    return rec


def iter_copos_item_xlsx(path: str, meta: dict | None = None):
    """Yield item dicts from a CoPOS 4.1 Item Database .xlsx export.

    ``meta`` (if given) is filled with ``sheet``, ``preamble``, ``headers``,
    ``ignored_headers``, ``extra_headers`` and ``rows_seen`` as parsing
    proceeds. Raises ValueError if no CoPOS item header row is found.
    """
    if meta is None:
        meta = {}
    meta.clear()
    meta.update({"sheet": "", "preamble": [], "headers": [], "ignored_headers": [],
                 "extra_headers": [], "rows_seen": 0})
    if not zipfile.is_zipfile(path):
        raise ValueError(f"Not an XLSX workbook: {path}")
    with zipfile.ZipFile(path) as z:
        shared = _read_shared_strings(z)
        targets = _sheet_targets(z)
        if not targets:
            raise ValueError(f"No worksheets found in {path}")
        for sheet_name, target in targets:
            preamble: list[str] = []
            headers: list[str] | None = None
            field_for_col: dict[int, str] = {}
            ignored: list[str] = []
            extras: list[str] = []
            for cells in _iter_sheet_rows(z, target, shared):
                if headers is None:
                    norm = [_nh(c) for c in cells]
                    if "upcplu" in norm and "description" in norm:
                        headers = [_clean_value(c) for c in cells]
                        for idx, h in enumerate(headers):
                            key = HEADER_MAP.get(_nh(h))
                            if key is None:
                                if _clean_value(h):
                                    ignored.append(h)
                            elif key in EXTRA_FIELDS:
                                extras.append(h)
                                field_for_col[idx] = key
                            else:
                                field_for_col[idx] = key
                        if "code" not in field_for_col.values() or \
                                "description" not in field_for_col.values():
                            headers = None
                            ignored = []
                            extras = []
                            field_for_col = {}
                            continue
                        meta.update({"sheet": sheet_name, "preamble": preamble,
                                     "headers": headers, "ignored_headers": ignored,
                                     "extra_headers": extras})
                    else:
                        if any(str(c).strip() for c in cells):
                            preamble.append(" ".join(str(c).strip() for c in cells if str(c).strip()))
                    continue
                if not any(str(c).strip() for c in cells):
                    continue
                rec = _normalize_record(cells, headers, field_for_col)
                if not rec.get("code"):
                    continue
                meta["rows_seen"] += 1
                yield rec
            if headers is not None:
                return
        raise ValueError(
            f"Not a CoPOS Item Database export (no 'UPC/PLU' + 'Description' header row in {path})")


def read_copos_item_xlsx(path: str) -> tuple[dict, list[dict]]:
    """Convenience: parse everything into a list (for inspection/tests)."""
    meta: dict = {}
    rows = list(iter_copos_item_xlsx(path, meta))
    return meta, rows
