"""Inventory database + online product lookup for UPC/EAN barcodes.

The lookup merges two free, no-key APIs:
  * UPCitemdb trial endpoint  - retail-oriented (title, brand, size, images, prices)
  * Open Food Facts           - food-oriented (brands, categories, quantity, image, nutrition)

Any network failure just produces a "not_found" record (stored with
lookup_status='not_found') so a scan is never lost because the network is down;
re-run the lookup later to fill the details in.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

USER_AGENT = "BarcodeInventoryApp/1.0 (personal inventory; python-urllib)"
REQUEST_TIMEOUT = 10  # seconds per provider request

UPCITEMDB_URL = "https://api.upcitemdb.com/prod/trial/lookup?upc={code}"

# --------------------------------------------------------------------------
# GTIN validation (UPC-A, EAN-13, EAN-8, GTIN-14, in-store codes...)
# --------------------------------------------------------------------------

def is_valid_gtin(code: str) -> bool:
    """Check digit validation for any GTIN: positions from the right are
    multiplied by 3,1,3,1... and the check digit must complete the sum
    to a multiple of 10."""
    if not code or not code.isdigit():
        return False
    if not (8 <= len(code) <= 14):
        return False
    total = sum(int(ch) * (3 if i % 2 == 0 else 1)
                for i, ch in enumerate(reversed(code[:-1])))
    return (10 - total % 10) % 10 == int(code[-1])


def collapse_doubled_gtin(code: str) -> str:
    """Undo a scanner that doubles every keystroke (e.g. 001122... -> 012...).

    A doubled keyboard-wedge burst produces 16/24/26/28-digit codes where
    each digit appears twice in a row (8/12/13/14-digit GTIN lengths when
    collapsed). The exact pair pattern is the signal, so collapse it even
    when the underlying code is a shelf label with a non-standard check
    digit; standard GTIN codes pass through untouched.
    """
    if len(code) in (16, 24, 26, 28) and code[0::2] == code[1::2]:
        return code[0::2]
    return code


def normalize_code(raw: str) -> str:
    """Strip surrounding whitespace/newlines the scanner may append.

    The code is otherwise kept exactly as scanned: do not strip a leading
    zero. A 13-digit code with a leading zero is a valid EAN-13, and
    zero-stripping would corrupt GTIN-14 / UPC-A padding. Doubled-key scans
    (every digit repeated) are repaired when they collapse to a valid GTIN.
    """
    return collapse_doubled_gtin((raw or "").strip())


def repair_doubled_upcs(db, apply: bool = False) -> dict:
    """Collapse doubled-key UPCs already stored in an inventory database.

    Use after a keyboard-wedge/filter glitch stored codes with every digit
    repeated (16/24/26/28 chars). Existing target rows absorb the quantity;
    otherwise the bad UPC is renamed to its collapsed form. Returns a plan +
    counts (``apply=False`` only reports). Caller should back up first.
    """
    rows = db.all_products()
    todo = []
    for r in rows:
        bad = str(r.get("upc") or "")
        good = collapse_doubled_gtin(bad)
        if good != bad:
            todo.append((bad, good, int(r.get("quantity_on_hand") or 0)))
    summary = {
        "apply": bool(apply),
        "rows_before": len(rows),
        "found": len(todo),
        "renamed": 0, "merged": 0, "failed": 0,
        "examples": [{"bad": b, "good": g} for b, g, _ in todo[:10]],
    }
    if not apply or not todo:
        return summary
    now = db._now()
    with db._lock:
        for bad, good, _bad_qty in todo:
            try:
                cur = db.conn.execute("SELECT * FROM products WHERE upc = ?", (bad,))
                row = cur.fetchone()
                if row is None:
                    continue
                row = dict(row)
                existing = db.conn.execute(
                    "SELECT * FROM products WHERE upc = ?", (good,)).fetchone()
                if existing is not None:
                    existing = dict(existing)
                    qty = int(existing.get("quantity_on_hand") or 0) + int(row.get("quantity_on_hand") or 0)
                    shelf = int(existing.get("shelf_stock") or 0) + int(row.get("shelf_stock") or 0)
                    back = int(existing.get("back_stock") or 0) + int(row.get("back_stock") or 0)
                    if shelf + back != qty:
                        # keep the shelf+back = quantity invariant
                        shelf, back = split_stock_totals(qty, back)
                    db.conn.execute(
                        "UPDATE products SET quantity_on_hand = ?, shelf_stock = ?, "
                        "back_stock = ?, rev = COALESCE(rev, 0) + 1, updated_at = ? "
                        "WHERE upc = ?", (qty, shelf, back, now, good))
                    db.conn.execute("DELETE FROM products WHERE upc = ?", (bad,))
                    summary["merged"] += 1
                else:
                    db.conn.execute(
                        "UPDATE products SET upc = ?, rev = COALESCE(rev, 0) + 1, "
                        "updated_at = ? WHERE upc = ?", (good, now, bad))
                    summary["renamed"] += 1
                for sql in (
                    "UPDATE pending_lookups SET upc = ? WHERE upc = ?",
                    "UPDATE edit_history SET target = ? WHERE target = ?",
                ):
                    try:
                        db.conn.execute(sql, (good, bad))
                    except Exception:
                        pass
            except Exception:
                summary["failed"] += 1
        db.conn.commit()
    summary["rows_after"] = len(db.all_products())
    return summary


# --------------------------------------------------------------------------
# Unit conversion: metric -> English/US customary units for imported sizes
# --------------------------------------------------------------------------

OZ_GRAMS = 28.349523125      # 1 oz in grams
LB_GRAMS = 453.59237         # 1 lb in grams
FLOZ_ML = 29.5735295625      # 1 US fl oz in millilitres

_METRIC_UNITS = r'(?:mg|kg|grams?|ml|cl|dl|liters?|litres?|g|l)'
_ENGLISH_MEASURE = re.compile(
    r'(?<![\w.])(\d+(?:\.\d+)?)\s*(fl\.?\s*oz|ounces?|oz|lbs?|pounds?)\b\.?',
    re.I)
_METRIC_MEASURE = re.compile(
    r'(?<![\w.])(\d+(?:\.\d+)?)\s*((?:mg|kg|grams?|ml|cl|dl|liters?|litres?|g|l))\b',
    re.I)
_PAREN_METRIC = re.compile(
    r'\s*\(\s*\d+(?:\.\d+)?\s*' + _METRIC_UNITS + r'\s*\)', re.I)
_SLASH_METRIC_AFTER = re.compile(
    r'\s*/\s*\d+(?:\.\d+)?\s*' + _METRIC_UNITS + r'\b', re.I)
_SLASH_METRIC_BEFORE = re.compile(
    r'(?<![\w.])\d+(?:\.\d+)?\s*' + _METRIC_UNITS + r'\b\s*/\s*', re.I)
_BARE_NUMBER = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*$')


def _fmt_number(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def grams_to_imperial(grams: float) -> str:
    """Format a gram weight in US/English units ('1 oz', '7.2 oz', '1.1 lb').

    Rounds to the nearest 0.5 oz when within 1.5% (so 28 g -> 1 oz,
    170 g -> 6 oz, 226.8 g -> 8 oz), otherwise to one decimal; 16 oz or more
    becomes pounds.
    """
    oz = grams / OZ_GRAMS
    snapped = round(oz * 2) / 2
    if snapped > 0 and abs(oz - snapped) <= 0.015 * snapped:
        oz = snapped
    else:
        oz = round(oz, 1)
    if oz >= 16:
        lb = grams / LB_GRAMS
        snapped_lb = round(lb * 4) / 4
        if snapped_lb > 0 and abs(lb - snapped_lb) <= 0.015 * snapped_lb:
            lb = snapped_lb
        else:
            lb = round(lb, 1)
        return f"{_fmt_number(lb)} lb"
    return f"{_fmt_number(oz)} oz"


def ml_to_floz(ml: float) -> str:
    """Format a millilitre volume in US/English units ('11.2 fl oz')."""
    floz = ml / FLOZ_ML
    if floz >= 128:  # 1 US gallon
        gal = ml / (FLOZ_ML * 128)
        snapped = round(gal * 4) / 4
        if snapped > 0 and abs(gal - snapped) <= 0.015 * snapped:
            gal = snapped
        else:
            gal = round(gal, 2)
        return f"{_fmt_number(gal)} gal"
    return f"{_fmt_number(round(floz, 1))} fl oz"


def _metric_to_imperial(value: float, unit: str) -> str:
    unit = unit.lower()
    if unit in ("mg", "g", "gram", "grams", "kg"):
        grams = {"mg": value / 1000, "g": value, "gram": value,
                 "grams": value, "kg": value * 1000}[unit]
        return grams_to_imperial(grams)
    ml = {"ml": value, "cl": value * 10, "dl": value * 100,
          "l": value * 1000, "liter": value * 1000, "liters": value * 1000,
          "litre": value * 1000, "litres": value * 1000}[unit]
    return ml_to_floz(ml)


def _canonical_english(m: re.Match) -> str:
    num = _fmt_number(float(m.group(1)))
    unit = m.group(2).lower().replace(".", "").replace(" ", "")
    if unit == "floz":
        return f"{num} fl oz"
    if unit in ("oz", "ounce", "ounces"):
        return f"{num} oz"
    return f"{num} lb"


def to_english_measures(text: str, bare_grams: bool = False) -> str:
    """Convert metric weights/volumes in a size or serving string to US units.

    Examples: "500 g" -> "17.5 oz", "330 ml" -> "11.2 fl oz",
    "170 g / 6 Oz" -> "6 oz", "5 oz (142 g)" -> "5 oz",
    "1 portion (30 g)" -> "1 portion (1.1 oz)", "2 L" -> "67.6 fl oz".
    Strings that already carry an English measure are normalised and lose
    their redundant metric part; already-English strings are idempotent.
    With bare_grams=True a plain number (e.g. "28" from OFF
    serving_quantity) is treated as grams.
    """
    s = (text or "").strip()
    if not s:
        return s
    s = re.sub(r'\bONZ\b', 'oz', s, flags=re.I)
    if _ENGLISH_MEASURE.search(s):
        s = re.sub(r'\s*\(\s*\d+(?:\.\d+)?\s*' + _METRIC_UNITS + r'\s*/\s*',
                   ' (', s, flags=re.I)
        s = _PAREN_METRIC.sub("", s)
        s = _SLASH_METRIC_AFTER.sub("", s)
        s = _SLASH_METRIC_BEFORE.sub("", s)
        s = _METRIC_MEASURE.sub("", s)      # any leftover standalone metric
        s = re.sub(r'\(\s*\)', '', s)
        s = re.sub(r'[ \t]+', ' ', s).strip()
        if (s.startswith("(") and s.endswith(")")
                and s.count("(") == 1 and s.count(")") == 1):
            s = s[1:-1].strip()
        s = re.sub(r'^\s*[/|·]\s*', '', s)
        s = re.sub(r'\s*[/|·]\s*$', '', s)
        s = _ENGLISH_MEASURE.sub(_canonical_english, s)
        s = re.sub(r'\s+about\s*$', '', s, flags=re.I)
        s = re.sub(r'[ \t]+', ' ', s).strip()
    s = _METRIC_MEASURE.sub(
        lambda m: _metric_to_imperial(float(m.group(1)), m.group(2)), s)
    s = re.sub(r'[ \t]+', ' ', s).strip()
    m = re.fullmatch(r'(.+?)\s*\(\s*(.+?)\s*\)', s)
    if m and m.group(1) == m.group(2):
        s = m.group(1)
    if bare_grams:
        bm = _BARE_NUMBER.fullmatch(s)
        if bm:
            v = float(bm.group(1))
            if 5 <= v <= 5000:
                s = grams_to_imperial(v)
    return s


# --------------------------------------------------------------------------
# Brand normalization (consistent spacing + capitalization on import)
# --------------------------------------------------------------------------

_BRAND_CONNECTORS = {"of", "and", "the", "for", "with", "in", "on", "at",
                     "to", "a", "an", "by", "from"}
_BRAND_ACRONYMS = {"usa", "uk", "eu", "us", "uae", "nyc", "bbq", "llc", "ltd",
                   "inc", "plc", "gmbh", "sa", "nv", "ag", "bv", "ab", "oy",
                   "co", "cpg", "tv"}


def _cap_brand_letters(core: str) -> str:
    """Title-case one alphabetic chunk, respecting acronyms/mixed-case names."""
    letters = core.replace("'", "")
    if not letters.isalpha():
        return core
    low = letters.lower()
    if letters.isupper():
        if low in _BRAND_ACRONYMS:
            return core                      # USA, SA/NV, P&G ...
        if 2 <= len(letters) <= 4 and not any(ch in low for ch in "aeiou"):
            return core                      # consonant-only acronyms (NV, BBQ)
    if not (letters.isupper() or letters.islower()
            or re.fullmatch(r"[A-Z]{2,}[a-z]{1,2}", letters)):
        return core                          # intentional camel case: LesserEvil
    out, first = [], True
    for ch in core:
        if ch.isalpha():
            out.append(ch.upper() if first else ch.lower())
            first = False
        else:
            out.append(ch)
    return "".join(out)


def _title_brand_word(word: str) -> str:
    m = re.match(r"^([^A-Za-z0-9]*)(.*?)([^A-Za-z0-9]*)$", word)
    lead, core, tail = m.group(1), m.group(2), m.group(3)
    if not core:
        return word
    bits = re.split(r"([-/])", core)
    bits = [b if b in ("-", "/") else _cap_brand_letters(b) for b in bits]
    return lead + "".join(bits) + tail


def normalize_brand(value: str) -> str:
    """Normalize brand text: tidy spacing + consistent Title Case.

    - Whitespace (incl. NBSP/tabs/newlines) collapses and is trimmed.
    - Curly apostrophes become straight ones ("Mark’s" -> "Mark's"); a stray
      single-letter "s" after a word becomes "'s" ("Barbara s" -> "Barbara's").
    - all-lower / ALL-CAPS words become Capitalized ("KETTLE BRAND" ->
      "Kettle Brand", "living intentions" -> "Living Intentions"); short
      all-caps acronyms stay upper ("SA/NV", "USA"); deliberate mixed-case
      names are kept ("LesserEvil", "PopCorners"); "QUESt" (caps + 1-2
      trailing lowercase) is treated as an ALL-CAPS typo -> "Quest".
    - Hyphen/slash compounds are titled per part ("COCA-COLA" -> "Coca-Cola").
    - Small connectors (of, and, the, for, with, ...) are lowercased except
      as the first word ("Party Of" -> "Party of", "Snyder's of Hanover").
    """
    s = (value or "").replace("\u00a0", " ")
    s = s.replace("\u2019", "'").replace("\u2018", "'")
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""
    s = re.sub(r"(?<=[A-Za-z0-9])\s+[sS]\b(?=\s|$|[,.\-/&])", "'s", s)
    s = re.sub(r"\s+'", "'", s)
    out = []
    for i, w in enumerate(s.split(" ")):
        if w in ("-", "/", "&", "|"):
            out.append(w)
        elif w.lower() in _BRAND_CONNECTORS and i > 0:
            out.append(w.lower())
        else:
            out.append(_title_brand_word(w))
    return " ".join(out)


# --------------------------------------------------------------------------
# Grocery categories (preset list shared by all labeled databases)
# --------------------------------------------------------------------------

DEFAULT_CATEGORIES = [
    "Baby & Toddler",
    "Bakery & Bread",
    "Baking Supplies",
    "Beer, Wine & Spirits",
    "Beverages",
    "Breakfast & Cereal",
    "Broth & Stock",
    "Candy",
    "Canned Goods",
    "Cheese",
    "Chips & Crisps",
    "Chocolate",
    "Coffee",
    "Condiments",
    "Cookies",
    "Crackers",
    "Dips",
    "Dried Fruit & Trail Mix",
    "Floral & Plants",
    "Frozen Appetizers & Snacks",
    "Frozen Breakfast",
    "Frozen Fruit",
    "Frozen Meals",
    "Frozen Meat & Seafood",
    "Frozen Pizza",
    "Frozen Vegetables",
    "General Merchandise",
    "Health & Wellness",
    "Household Cleaning",
    "Household Essentials",
    "Housewares & Kitchen",
    "Ice Cream & Frozen Desserts",
    "International Foods",
    "Jams & Preserves",
    "Laundry Care",
    "Meat",
    "Milk",
    "Nut Butters",
    "Nuts & Seeds",
    "Oils & Vinegars",
    "Other Dairy",
    "Packaged Meals",
    "Pasta & Noodles",
    "Personal Care",
    "Pet Food & Supplies",
    "Popcorn, Puffs & Pretzels",
    "Poultry",
    "Produce",
    "Rice & Grains",
    "Salad Dressings",
    "Salsa",
    "Sauces & Marinades",
    "Seasonal & Party",
    "Seasonings & Spices",
    "Side Dishes",
    "Snack Bars & Fruit Snacks",
    "Soup",
    "Sweet Spreads",
    "Tea",
    "Yogurt",
]


def normalize_category_label(value: str) -> str:
    """House style for category names: trimmed/collapsed + Title Case."""
    s = re.sub(r"\s+", " ", (value or "").replace("\u00a0", " ")).strip()
    return normalize_brand(s)


def resolve_preset_category(raw, categories=None) -> str:
    """Return the preset category matching raw text (case-insensitive),
    or "" when it isn't one of the presets. Used to filter categories
    imported by online providers."""
    if not raw:
        return ""
    pool = categories if categories is not None else DEFAULT_CATEGORIES
    key = re.sub(r"\s+", " ", str(raw).replace("_", " ")).strip().lower()
    for cat in pool:
        if cat.lower() == key:
            return cat
    return ""


# Ordered keyword rulebook for inferring a preset category from product
# text. First match wins: earlier rules are more specific/product-noun-like
# ("cheese puffs" before "cheese", "chips" before "salt", "bakery" before
# "produce").
_RULES = [
    # 1-9: non-food & household (specific patterns, evaluated early) ---------
    (r"power (?:adapter|cord|supply)|dc-in|connector|charger|\bcables?\b|"
     r"headphones?|earbuds?|\belectronics\b|\btoys?\b|magazines?|stationery|"
     r"notebooks?|\bpencils?\b|school supplies|gift cards?",
     "General Merchandise"),
    (r"paper towels?|toilet paper|toilet tissue|bath tissue|trash bags?|"
     r"garbage bags?|\bfoil\b|plastic wrap|cling wrap|\bbatteries\b|"
     r"light bulbs?|paper plates?|napkins?|storage bags?|zip ?loc",
     "Household Essentials"),
    (r"laundry|fabric softener|dryer sheets?|stain remover|\bdetergents?\b",
     "Laundry Care"),
    (r"cleaner|cleaning|disinfectant|bleach|dish soap|dishwasher|sponges?|"
     r"\bmop\b|broom|air freshener|freshener|\bwipes?\b",
     "Household Cleaning"),
    (r"\bvitamins?\b|\bsupplements?\b|probiotic|melatonin|\bmedicines?\b|"
     r"pain reliever|ibuprofen|acetaminophen|aspirin|\bcough\b|allergy|"
     r"antacid|first aid|bandages?|band-aids?|thermometer|\botc\b",
     "Health & Wellness"),
    (r"\b(?:baby|infant|toddler|newborn)\b.*\b(?:food|formula|diapers?|"
     r"wipes?|lotion|shampoo|wash|care|snacks?|cereal|puree|bottle|sippy)\b|"
     r"diapers?|baby wipes|pacifier|sippy|nappies|\bformula\b",
     "Baby & Toddler"),
    (r"(?:\b(?:dog|cat|puppy|kitten)\b.*\b(?:food|treats?|chow|biscuits?|"
     r"chews?|litter)\b)|pet food|\bpets?\b|bird seed|puppy pads?|"
     r"dog food|cat food|cat litter|dog treats?|cat treats?",
     "Pet Food & Supplies"),
    (r"shampoo|conditioner|\bsoaps?\b|body wash|deodorant|toothpaste|"
     r"toothbrush|mouthwash|\boral\b|razors?|shaving|\bshave\b|lotion|"
     r"sunscreen|feminine|tampons?|sanitary pads?|hand sanitizer|sanitizer|"
     r"toiletries|personal care", "Personal Care"),
    (r"makeup|lipstick|mascara|foundation\b|skincare|skin care|moisturizer|"
     r"serum\b|eyeliner|nail polish|perfume|cologne|cosmetics?",
     "Cosmetics & Skincare"),
    # 10-17: frozen & ice cream ----------------------------------------------
    (r"ice cream|frozen yogurt|sorbet|gelato|popsicles?|frozen .*\b"
     r"(?:desserts?|pies?|novelt\w*)\b", "Ice Cream & Frozen Desserts"),
    (r"(?<!fresh & )(?<!fresh and )\bfrozen\b.*\bpizza\b", "Frozen Pizza"),
    (r"(?<!fresh & )(?<!fresh and )\bfrozen\b.*\b(?:appetizers?|snacks?|rolls?|spring rolls?|"
     r"egg rolls?|potstickers?|dumplings?|mozzarella sticks?|taquitos?|"
     r"nuggets?)\b", "Frozen Appetizers & Snacks"),
    (r"(?<!fresh & )(?<!fresh and )\bfrozen\b.*\b(?:breakfast|waffles?|pancakes?)\b", "Frozen Breakfast"),
    (r"(?<!fresh & )(?<!fresh and )\bfrozen\b.*\b(?:fruit|berries|berry|blueberr\w*|strawberr\w*|"
     r"raspberr\w*|mango|peaches?|pineapple|cherries|smoothie)\b",
     "Frozen Fruit"),
    (r"(?<!fresh & )(?<!fresh and )\bfrozen\b.*\b(?:vegetables?|\bveg\b|fries?|potato(?:es)?|\bcorn\b|"
     r"peas|broccoli|spinach|green beans|carrots|cauliflower|stir[- ]?fry|"
     r"florets|medley|blend|lentil)\b", "Frozen Vegetables"),
    (r"(?<!fresh & )(?<!fresh and )\bfrozen\b.*\b(?:chicken|fish|shrimp|meat|seafood|beef|pork|turkey|"
     r"salmon|tenders?|patties|poultry|sausage)\b", "Frozen Meat & Seafood"),
    (r"(?<!fresh & )(?<!fresh and )\bfrozen\b.*\b(?:meals?|dinners?|entrees?|bowls?|burritos?)\b",
     "Frozen Meals"),
    # 18-26: snacks -------------------------------------------------------------
    (r"popcorners|popcorn|kettle corn|popped corn",
     "Popcorn, Puffs & Pretzels"),
    (r"cheese puffs?|cheese balls?|chickpea puffs?|\bpuffs?\b(?!\s*pastry)",
     "Popcorn, Puffs & Pretzels"),
    (r"snack bars?|granola bars?|protein bars?|energy bars?|fruit snacks?|"
     r"applesauce pouches?|fruit pouches?|fruit leather",
     "Snack Bars & Fruit Snacks"),
    (r"\bcookies?\b|\bwafers?\b", "Cookies"),
    (r"chocolate chips?|baking chips?", "Baking Supplies"),
    (r"\bchips?\b|(?<!pretzel )\bcrisps?\b|veggie straws?|\btostones?\b|"
     r"\btotopos\b|tortilla chips?|pita chips?|bagel chips?|pork rinds?|"
     r"chicharr\w*|plantain (?:chips?|crisps?)|corn chips?|sed[oa]?y",
     "Chips & Crisps"),
    (r"hummus|guacamole|\bdips?\b|queso\b|tzatziki", "Dips"),
    (r"\bpretzels?\b", "Popcorn, Puffs & Pretzels"),
    (r"\bcrackers?\b|crispbread|graham crackers?", "Crackers"),
    # 27-30: packaged meals / soups / broths / bakery specifics ---------------
    (r"macaroni (?:and|&) cheese|mac ?(?:&|and) ?cheese|hamburger helper|"
     r"tuna helper|instant noodles?|\bramen\b|meal kits?", "Packaged Meals"),
    (r"\bsoups?\b|\bbisque\b|\bchowder\b", "Soup"),
    (r"\bbroths?\b|\bstocks?\b|\bbouillon\b|consomm[eé]", "Broth & Stock"),
    (r"cinnamon rolls?|cinnamon buns?|flour tortillas?|corn tortillas?|"
     r"wheat tortillas?", "Bakery & Bread"),
    # 31-36: condiments, sauces, oils, seasonings ------------------------------
    (r"\bketchup\b|\bmustard\b|\bmayonnaise\b|\bmayo\b|\brelish\b|"
     r"horseradish|tartar sauce", "Condiments"),
    (r"\bsalsa\b|\bpicante\b|pico de gallo", "Salsa"),
    (r"\bsauce\b|\bmarinades?\b|teriyaki|sriracha|\bbbq\b|\bbarbecue\b|"
     r"\bpesto\b|\bgravy\b", "Sauces & Marinades"),
    (r"olive oil|avocado oil|coconut oil|canola oil|vegetable oil|sesame oil|"
     r"peanut oil|cooking spray|oil spray|\bvinegar\b|balsamic",
     "Oils & Vinegars"),
    (r"\bdressings?\b|vinaigrette", "Salad Dressings"),
    (r"\bspices?\b|\bseasonings?\b|\bsalt\b|(?<!dr )(?<!dr\. )\bpepper\b|"
     r"\bcumin\b|paprika|\bcinnamon\b|nutmeg|oregano|\brush\b|"
     r"garlic powder|onion powder|chili powder|everything bagel",
     "Seasonings & Spices"),
    # 37-39: spreads -------------------------------------------------------------
    (r"peanut butter|almond butter|cashew butter|nut butter|nut spread|"
     r"sunflower butter", "Nut Butters"),
    (r"apple butter|fruit butter|fruit spread", "Jams & Preserves"),
    (r"nutella|chocolate spread|marshmallow (?:fluff|cream|spread)|"
     r"sweet spread|caramel spread|hot fudge", "Sweet Spreads"),
    # 40-44: dairy & eggs ---------------------------------------------------------
    (r"cream cheese", "Cheese"),
    (r"\bcheddar\b|mozzarella|parmesan|\bfeta\b|provolone|swiss cheese|"
     r"pepper jack|colby|ricotta|\bbrie\b|gouda|\bcheese\b", "Cheese"),
    (r"cottage cheese|sour cream|whipped cream|half ?(?:&|and) ?half|"
     r"buttermilk|\beggs?\b|egg whites?", "Other Dairy"),
    (r"\bmilk\b|oat milk|almond milk|soy milk|creamers?\b|"
     r"\bcream\b(?! cheese)", "Milk"),
    (r"\byogurt\b|\byoghurt\b|\bkefir\b", "Yogurt"),
    # 45-46: breakfast & baking ---------------------------------------------------
    (r"\bcereals?\b|oatmeal|muesli|\bgranola\b|\boats?\b|"
     r"pancake(?:s| mix)?|waffle mix|\bsyrups?\b|\bbreakfast\b",
     "Breakfast & Cereal"),
    (r"\bflour\b|\bsugars?\b(?![- ]?free)|baking (?:soda|powder|mix|supplies)|"
     r"\byeast\b|frosting|icing\b|sprinkles|brownie mix|muffin mix|"
     r"cake mix|cookie mix|\bextracts?\b|vanilla extract|cornstarch|"
     r"sweetener", "Baking Supplies"),
    # 47-49: meat, seafood, poultry -----------------------------------------------
    (r"\btuna\b|\bsalmon\b|\bshrimp\b|\bprawns?\b|\bfish\b|\bcrab\b|"
     r"\blobster\b|\boysters?\b|\bclams?\b|\bmussels?\b|\bscallops?\b|"
     r"tilapia|\bcod\b|\bsardines?\b|anchov\w*|calamari|\bsquid\b",
     "Seafood"),
    (r"\bchicken\b|\bturkey\b|\bduck\b|\bpoultry\b", "Poultry"),
    (r"\bbeef\b|\bpork\b|\blamb\b|\bveal\b|\bsteak\b|\bsausage\b|"
     r"\bbacon\b|\bham\b|\bmeatballs?\b|hot dogs?|\bjerky\b", "Meat"),
    # 50: jams & preserves ----------------------------------------------------------
    (r"\bjam\b|\bjelly\b|preserves?|marmalade|\bhoney\b", "Jams & Preserves"),
    # 51-55: beverages ----------------------------------------------------------------
    (r"root beer|ginger ale|apple cider|sparkling cider", "Beverages"),
    (r"\bbeer\b|\bale\b|\blager\b|\bstout\b|\bipa\b|\bcider\b|"
     r"\bwine\b|\bwhisk(?:e)?y\b|\bvodka\b|\btequila\b|\brum\b|\bgin\b|"
     r"\bliquor\b|\bspirits\b|\bbourbon\b|champagne|prosecco|\bseltzer\b",
     "Beer, Wine & Spirits"),
    (r"\bcoffee\b|espresso|cold brew|k-?cups?|coffee pods?|cappuccino|"
     r"\blatte\b", "Coffee"),
    (r"\btea\b|\bchai\b|matcha|herbal tea|iced tea", "Tea"),
    (r"\bjuice\b|lemonade|\bades?\b|sports? drinks?|energy drinks?|\bsoda\b|"
     r"\bcola\b|soft drinks?|\bwater\b(?! chestnut)|sparkling water|"
     r"coconut water|drink mix|kool-?aid|gatorade|powerade|electrolyte|"
     r"smoothie", "Beverages"),
    # 56: bakery ------------------------------------------------------------------------
    (r"\bbread\b|\bbagels?\b|\bbaguettes?\b|\brolls?\b|\bbuns?\b|"
     r"croissants?|\bmuffins?\b|\bdonuts?\b|\btortillas?\b|pita bread|"
     r"flatbread|\bbakery\b|\bcakes?\b|\bcupcakes?\b|\bpies?\b|"
     r"\bpastr(?:y|ies)\b|puff pastry", "Bakery & Bread"),
    # 57-58: chocolate & candy ------------------------------------------------------------
    (r"\bchocolate\b|\bcocoa\b|\btruffles?\b|\bfudge\b", "Chocolate"),
    (r"\bcand(?:y|ies)\b|\bgummies\b|\bgummy\b|\bgum\b|\bmints?\b|"
     r"lollipops?|licorice|skittles|starburst|sour patch|jelly beans|"
     r"marshmallows?", "Candy"),
    # 59: canned goods ----------------------------------------------------------------------
    (r"\bcanned\b|\bjarred\b|\bpickles?\b|\bolives\b|sauerkraut|"
     r"\bchickpeas?\b|garbanzo", "Canned Goods"),
    # 60: produce ---------------------------------------------------------------------------
    (r"\bproduce\b|fresh (?:fruit|vegetables?|herbs?)|lettuce|romaine|"
     r"\bspinach\b|\bkale\b|arugula|\btomato(?:es)?\b|\bonions?\b|"
     r"bell peppers?|\bpotato(?:es)?\b|\bcarrots?\b|\bbroccoli\b|"
     r"cauliflower|cucumbers?|\bbananas?\b|\bapples?\b|\boranges?\b|"
     r"\bgrapes?\b|\bberries\b|strawberr\w*|blueberr\w*|raspberr\w*|"
     r"avocado(?:es)?|salad (?:kit|blend|greens)|cilantro|\bparsley\b|"
     r"\bbasil\b|\bmushrooms?\b|cabbage|\bcelery\b|\blemons?\b|"
     r"\blimes?\b|\bpears?\b|\bpeaches?\b|\bplums?\b|mango(?:es)?|"
     r"melon|watermelon|pineapple|\bkiwi\b|zucchini|\bsquash\b|"
     r"green beans|eggplant|sweet corn", "Produce"),
    # 61-62: pasta & grains ------------------------------------------------------------------
    (r"\bpasta\b|spaghetti|macaroni|penne|fettuccine|linguine|rigatoni|"
     r"lasagna|orzo|egg noodles?|\bnoodles?\b|udon|soba", "Pasta & Noodles"),
    (r"\brice\b|\bquinoa\b|couscous|\bbarley\b|bulgur|\blentils?\b|"
     r"dry beans?|dried beans?|\bgrains?\b|\bbeans\b", "Rice & Grains"),
    # 63: international ------------------------------------------------------------------------
    (r"international|\bmexican\b|\blatin[ao]?\b|\bspanish\b|\basian\b|"
     r"\bchinese\b|\bjapanese\b|\bkorean\b|\bthai\b|vietnamese|"
     r"\bindian\b|\bitalian\b|mediterranean|\bgreek\b|middle eastern|"
     r"\bkosher\b|\bhalal\b|\bmiso\b|\btamari\b", "International Foods"),
    # 64-66: remaining non-food ------------------------------------------------------------------
    (r"cookware|bakeware|utensils?|dishware|\bplates?\b|\bbowls?\b|\bmugs?\b|"
     r"kitchen gadgets?|kitchen towels?|storage containers?|cutting board|"
     r"tupperware", "Housewares & Kitchen"),
    (r"floral|bouquet|\bflowers?\b|\broses?\b|tulips?|potted|live plant|"
     r"garden supplies|gardening|planter", "Floral & Plants"),
    (r"seasonal|holiday|christmas|halloween|\beaster\b|valentine|thanksgiving|"
     r"party supplies|party decorations|party favors|balloons?|gift wrap|"
     r"wrapping paper|greeting card|costume", "Seasonal & Party"),
]
_CATEGORY_RULE_RES = [(re.compile(pat, re.I), cat, idx)
                      for idx, (pat, cat) in enumerate(_RULES)]


def infer_category(raw_category="", title="", brand="", description="",
                   categories=None) -> str:
    """Auto-assign a preset category to an imported product.

    Order of resolution:
      1. Raw provider category that *is* a preset name (exact,
         case-insensitive, also per ">" breadcrumb segment).
      2. Rulebook over the title, provider category and brand name: the
         match from the earliest (most specific) rule wins (title beats
         category beats brand on ties). E.g. title "Wavy Sea Salt" +
         category "Wavy potato crisps" -> Chips & Crisps; title "WHITE
         CORN TORTILLA CHIPS" beats a bogus "Pretzels" category.
      3. Rulebook on the description, only if nothing resolved yet.
      4. "" — no confident match, left blank for a manual pick.
    Only presets from ``categories`` (default DEFAULT_CATEGORIES) are
    returned.
    """
    pool = list(categories) if categories else list(DEFAULT_CATEGORIES)
    pool_keys = {c.lower(): c for c in pool}

    def keyword_hit(text: str):
        text = re.sub(r"\s+", " ", str(text or "")).strip().lower()
        if not text:
            return None
        for rx, cat, idx in _CATEGORY_RULE_RES:
            if cat.lower() in pool_keys and rx.search(text):
                return pool_keys[cat.lower()], idx
        return None

    raw = re.sub(r"\s+", " ", str(raw_category or "")).replace("_", " ").strip()
    if raw:
        keys = [raw.lower()] + [seg.strip().lower()
                                for seg in raw.split(">")]
        for key in keys:
            if key in pool_keys:
                return pool_keys[key]
        resolved = resolve_preset_category(raw, pool)
        if resolved:
            return resolved
    candidates = []
    for priority, text in enumerate((title, raw, brand)):
        hit = keyword_hit(text)
        if hit:
            candidates.append((hit[1], priority, hit[0]))
    if candidates:
        # lower rule index = more specific product-type match;
        # on equal rule index prefer title, then category, then brand
        return min(candidates)[2]
    desc_hit = keyword_hit(description)
    if desc_hit:
        return desc_hit[0]
    return ""


def default_databases_dir() -> Path:
    """Default labeled database folder: ``$BARCODE_DB_DIR`` else ./databases."""
    env = os.environ.get("BARCODE_DB_DIR")
    if env and str(env).strip():
        return Path(env).expanduser()
    return Path(__file__).resolve().parent / DATABASES_DIRNAME


class CategoryRegistry:
    """Persistent shared list of allowed product categories.

    Starts from DEFAULT_CATEGORIES; user-added categories live in
    ``<base_dir>/categories.json`` next to the labeled *.db files. The list
    is always returned alphabetically (case-insensitive).
    """

    def __init__(self, base_dir=None):
        if base_dir is None:
            base_dir = default_databases_dir()
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "categories.json"

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        if isinstance(data, dict):
            data = data.get("categories")
        if not isinstance(data, list):
            return None
        out = []
        for item in data:
            if isinstance(item, str) and item.strip():
                out.append(re.sub(r"\s+", " ", item).strip())
        return out

    def list_categories(self) -> list[str]:
        saved = self._load()
        cats = list(saved) if saved is not None else list(DEFAULT_CATEGORIES)
        return sorted(cats, key=str.lower)

    def _save(self, cats: list[str]) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(sorted(cats, key=str.lower), indent=1, ensure_ascii=False),
            encoding="utf-8")

    def add(self, name: str) -> tuple[bool, str]:
        """Add a new category to the shared preset list.

        Returns (ok, label_or_error). The label is normalized (spacing +
        Title Case) and duplicates are refused case-insensitively.
        """
        label = normalize_category_label(name)
        if not label:
            return False, "Enter a category name."
        if len(label) > 80:
            return False, "Category name is too long."
        existing = self.list_categories()
        if any(c.lower() == label.lower() for c in existing):
            return False, f"'{label}' is already a category."
        self._save(existing + [label])
        return True, label

    def rename(self, old: str, new: str) -> tuple[bool, str]:
        """Rename a category (case-insensitive match) in the shared list."""
        lookup = normalize_category_label(old)
        label = normalize_category_label(new)
        if not lookup:
            return False, "Select a category to rename."
        if not label:
            return False, "Enter a category name."
        if len(label) > 80:
            return False, "Category name is too long."
        existing = self.list_categories()
        current = next((c for c in existing if c.lower() == lookup.lower()), None)
        if current is None:
            return False, f"Category '{lookup}' was not found."
        if any(c.lower() == label.lower() and c != current for c in existing):
            return False, f"'{label}' is already a category."
        if label == current:
            return False, f"'{current}' already has that name."
        updated = [label if c == current else c for c in existing]
        self._save(updated)
        return True, label

    def remove(self, name: str) -> tuple[bool, str]:
        """Delete a category (case-insensitive match) from the shared list."""
        lookup = normalize_category_label(name)
        if not lookup:
            return False, "Select a category to delete."
        existing = self.list_categories()
        current = next((c for c in existing if c.lower() == lookup.lower()), None)
        if current is None:
            return False, f"Category '{lookup}' was not found."
        self._save([c for c in existing if c != current])
        return True, current


# --------------------------------------------------------------------------
# Online lookup
# --------------------------------------------------------------------------


def _fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        return resp.read().decode("utf-8", "replace")


def _fetch_json(url: str):
    return json.loads(_fetch_text(url))


# Each provider function takes a barcode and returns (status, fields):
#   ("found", {...}) | ("not_found", {})
# Network / HTTP failures propagate as exceptions; the chain treats them as
# errors (worth retrying) and continues with the next provider.

OFF_FIELDS = ("product_name,brands,manufacturing_places,generic_name,"
              "categories,quantity,serving_quantity,image_front_url,image_url,"
              "nutriments,allergens,ingredients_text")


def _parse_off_product(p: dict) -> dict:
    nutriments = p.get("nutriments")
    return {
        "title": p.get("product_name") or "",
        "brand": (p.get("brands") or "").split(",")[0].strip(),
        "vendor": p.get("manufacturing_places") or "",
        "description": p.get("generic_name") or "",
        "category": p.get("categories") or "",
        "size": p.get("quantity") or p.get("serving_quantity") or "",
        "image_url": p.get("image_front_url") or p.get("image_url") or "",
        "nutriments": json.dumps(nutriments, sort_keys=True) if nutriments else "",
        "allergens": p.get("allergens") or "",
        "ingredients": p.get("ingredients_text") or "",
    }


def make_off_provider(host: str):
    """Provider for one Open * Facts database host."""
    def provider(code: str) -> tuple[str, dict]:
        url = f"https://{host}/api/v2/product/{code}.json?fields={OFF_FIELDS}"
        try:
            data = _fetch_json(url)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:  # not found (or another Open * Facts type)
                exc.close()
                return "not_found", {}
            raise
        if data.get("status") != 1:
            return "not_found", {}
        return "found", _parse_off_product(data.get("product") or {})
    return provider


def provider_upcitemdb(code: str) -> tuple[str, dict]:
    """UPCitemdb trial lookup (free, no key; ~100 requests/day)."""
    try:
        data = _fetch_json(UPCITEMDB_URL.format(code=code))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            exc.close()
            return "not_found", {}
        raise
    items = data.get("items") or []
    if not items:
        return "not_found", {}
    it = items[0]
    images = it.get("images") or []
    return "found", {
        "title": it.get("title") or "",
        "brand": it.get("brand") or "",
        "vendor": it.get("manufacturer") or "",
        "description": it.get("description") or "",
        "category": it.get("category") or "",
        "size": it.get("size") or "",
        "image_url": images[0] if images else "",
    }


OPENGTINDB_URL = ("https://opengtindb.org/?ean={code}&cmd=query"
                  "&queryid=400000000")


def parse_opengtindb(text: str) -> dict | None:
    """Parse an opengtindb.org text response; None when it has no product."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line == "---" or "=" not in line:
            continue
        key, _, value = line.partition("=")
        fields[key.strip()] = value.strip()
    if fields.get("error") != "0":
        return None
    title = fields.get("detailname") or fields.get("name") or ""
    if not title:
        return None
    cats = [c for c in (fields.get("maincat"), fields.get("subcat")) if c]
    return {
        "title": title,
        "brand": fields.get("vendor") or "",
        "description": fields.get("descr") or "",
        "category": " > ".join(cats),
        "size": "",
        "image_url": "",
    }


def provider_opengtindb(code: str) -> tuple[str, dict]:
    """Open EAN / GTIN database (free demo queryid; may be rate-limited)."""
    parsed = parse_opengtindb(_fetch_text(OPENGTINDB_URL.format(code=code)))
    if not parsed:
        return "not_found", {}
    return "found", parsed


def provider_openlibrary(code: str) -> tuple[str, dict]:
    """Open Library ISBN lookup (books only: ISBN-13 codes 978/979)."""
    if len(code) != 13 or not code.startswith(("978", "979")):
        return "not_found", {}
    url = f"https://openlibrary.org/isbn/{code}.json"
    try:
        data = _fetch_json(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            exc.close()
            return "not_found", {}
        raise
    if not isinstance(data, dict) or data.get("error") or not data.get("title"):
        return "not_found", {}
    publishers = data.get("publishers") or []
    covers = data.get("covers") or []
    pages = data.get("number_of_pages")
    cover_id = covers[0] if covers and isinstance(covers[0], int) else 0
    return "found", {
        "title": data.get("title") or "",
        "brand": publishers[0] if publishers else "",
        "vendor": "",
        "description": "",
        "category": "Books",
        "size": f"{pages} pages" if pages else "",
        "image_url": (f"https://covers.openlibrary.org/b/id/{cover_id}-L.jpg"
                      if cover_id > 0 else ""),
        "nutriments": "",
        "allergens": "",
        "ingredients": "",
    }


# Linear fallback order: the first provider that finds the product wins.
# The Open * Facts family is unlimited and keyless, so it comes first (and
# covers most groceries); UPCitemdb (100 free lookups/day) is only asked when
# all Open * Facts databases miss; Open Library is gated to ISBN-13 codes.
PROVIDERS = [
    ("openfoodfacts", make_off_provider("world.openfoodfacts.org")),
    ("openbeautyfacts", make_off_provider("world.openbeautyfacts.org")),
    ("openpetfoodfacts", make_off_provider("world.openpetfoodfacts.org")),
    ("openproductsfacts", make_off_provider("world.openproductsfacts.org")),
    ("upcitemdb", provider_upcitemdb),
    ("opengtindb", provider_opengtindb),
    ("openlibrary", provider_openlibrary),
]


def lookup_chain(code: str) -> tuple[dict, list[str], bool]:
    """Try providers in PROVIDERS order; the first hit wins.

    "Not found" simply moves on to the next source. A provider exception
    (timeout, DNS failure, HTTP error) sets ``had_error`` and also moves on;
    after two consecutive failures with no clean answer the connection is
    assumed to be down and the chain stops early instead of waiting on every
    host. Returns (info, [hit_source], had_error).
    """
    hits: list[str] = []
    had_error = False
    error_streak = 0
    for name, provider in PROVIDERS:
        try:
            status, fields = provider(code)
        except Exception as exc:
            # HTTPError carries an open response body; close it so sockets/
            # temp files aren't left for the GC (Python 3.14 ResourceWarning).
            close = getattr(exc, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            had_error = True
            error_streak += 1
            if error_streak >= 2:
                break
            continue
        error_streak = 0
        if status == "found":
            info = dict(fields)
            # Imported weights/measures always land in English/US units.
            if info.get("size"):
                info["size"] = to_english_measures(str(info["size"]),
                                                   bare_grams=True)
            # Imported brand names share one spacing/capitalization style.
            if info.get("brand"):
                info["brand"] = normalize_brand(str(info["brand"]))
            # Conform/assign a preset grocery category (or leave blank when
            # nothing resolves — the user picks one from the dropdown).
            info["category"] = infer_category(
                raw_category=info.get("category") or "",
                title=info.get("title") or "",
                brand=info.get("brand") or "",
                description=info.get("description") or "")
            info["lookup_status"] = "found"
            return info, [name], had_error
    return {"lookup_status": "not_found"}, hits, had_error


def lookup_and_report(code: str) -> tuple[dict, list[str]]:
    """Linear lookup with fallback: returns (info, [provider_that_hit])."""
    info, hits, _had_error = lookup_chain(code)
    return info, hits


# --------------------------------------------------------------------------
# GS1 Verified lookup (manual assist + GTIN normalization)
# --------------------------------------------------------------------------

def gtin14(code: str) -> str:
    """Canonical GTIN-14 for a code: digits only, left-padded with zeros.

    This is the "leading 00" correction GS1 applies before matching a
    product: UPC-A 850077328084 becomes GTIN-14 00850077328084. Returns
    "" if the input contains no digits.
    """
    digits = re.sub(r"\D", "", code or "")
    return digits[-14:].zfill(14) if digits else ""


def gs1_verified_url(code: str) -> str:
    """Public GS1 "Verified by GS1" results page URL for a code.

    The page is interactive (Terms of Use + Google reCAPTCHA, 30 free
    queries per 24 h), so it is a manual browser lookup rather than an
    automated provider. The GTIN is zero-padded to GTIN-14 for the query.
    """
    return ("https://www.gs1.org/services/verified-by-gs1/results"
            f"?gtin={gtin14(code)}")


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    upc              TEXT PRIMARY KEY,
    title            TEXT DEFAULT '',
    brand            TEXT DEFAULT '',
    vendor           TEXT DEFAULT '',
    description      TEXT DEFAULT '',
    category         TEXT DEFAULT '',
    gpc_category     TEXT DEFAULT '',            -- GS1 Global Product Category
    size             TEXT DEFAULT '',
    image_url        TEXT DEFAULT '',
    srp              REAL,                        -- suggested retail price
    cost             REAL,                        -- unit cost
    shelf_stock      INTEGER DEFAULT 0,           -- units on shelf
    back_stock       INTEGER DEFAULT 0,           -- units in back stock
    discontinued     INTEGER NOT NULL DEFAULT 0,  -- kept for reference, no longer carried
    manually_populated INTEGER NOT NULL DEFAULT 0, -- manually populated; hide Found/Not found highlight
    allergens        TEXT DEFAULT '',
    ingredients      TEXT DEFAULT '',
    nutriments       TEXT DEFAULT '',
    lookup_status    TEXT DEFAULT 'not_found',   -- found | not_found
    lookup_sources   TEXT DEFAULT '',            -- csv of providers that hit
    lookup_attempted_at TEXT DEFAULT '',          -- last completed local lookup attempt
    quantity_on_hand INTEGER DEFAULT 0,
    last_scanned_at  TEXT DEFAULT '',
    created_at       TEXT DEFAULT '',
    updated_at       TEXT DEFAULT '',
    rev              INTEGER DEFAULT 0,
    created_by       TEXT DEFAULT '',
    updated_by       TEXT DEFAULT ''
);
"""

PENDING_SCHEMA = """
CREATE TABLE IF NOT EXISTS pending_lookups (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    upc       TEXT NOT NULL UNIQUE,
    queued_at TEXT NOT NULL
);
"""

EDIT_HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS edit_history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    username     TEXT NOT NULL,
    actor        TEXT NOT NULL DEFAULT '',
    action       TEXT NOT NULL,
    target       TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL DEFAULT '',
    before_json  TEXT NOT NULL DEFAULT '',
    after_json   TEXT NOT NULL DEFAULT '',
    changes_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_edit_history_user ON edit_history(username, id DESC);
"""


def move_product_to_database(source: "InventoryDB", dest: "InventoryDB",
                             code: str, discontinued=None) -> dict:
    """Move one product row from source DB to destination DB locally.

    Destination must not already have an active row for this UPC. Source row
    is removed after the destination insert succeeds; source cleanup is
    best-effort rollback if the delete fails. Metadata/stock fields are copied.
    """
    code = str(code or "").strip()
    row = source.get(code)
    if row is None:
        raise LookupError(f"Product {code} not found in source database")
    existing = dest.get(code)
    if existing is not None:
        raise ValueError(f"UPC {code} already exists in destination database")
    rec = dict(row)
    rec.pop("rev", None)
    rec["created_by"] = rec.get("created_by") or ""
    rec["updated_by"] = ""
    if discontinued is not None:
        rec["discontinued"] = coerce_flag_safe(discontinued, "discontinued")
    result = dest.import_product(rec, overwrite=False)
    if result != "added":
        raise ValueError(f"Could not add UPC {code} to destination database")
    try:
        deleted = InventoryDB.delete(source, code, history=False)
        if not deleted:
            # Undo the destination insert if the source row vanished won't happen.
            raise RuntimeError(f"Could not remove UPC {code} from source database")
    except Exception:
        try:
            InventoryDB.delete(dest, code, history=False)
        except Exception:
            pass
        raise
    return dict(rec)


def desktop_history_user() -> str:
    """Stable local user key for per-user undo history (desktop has no login)."""
    override = (os.environ.get("INVENTORY_UNDO_USER")
                or os.environ.get("SPOILAGE_UNDO_USER") or "").strip()
    if override:
        return override.lower()[:100]
    try:
        name = getpass.getuser()
    except Exception:
        name = os.environ.get("USER") or os.environ.get("USERNAME") or "local"
    return (str(name).strip() or "local").lower()[:100]


def desktop_history_actor() -> str:
    override = (os.environ.get("INVENTORY_UNDO_USER")
                or os.environ.get("SPOILAGE_UNDO_USER") or "").strip()
    if override:
        return override[:80]
    try:
        name = getpass.getuser()
    except Exception:
        name = os.environ.get("USER") or os.environ.get("USERNAME") or "local"
    return str(name).strip() or "local"

TEXT_FIELDS = ("title", "brand", "vendor", "description", "category",
               "gpc_category", "size", "image_url", "allergens",
               "ingredients", "nutriments")
PRICE_FIELDS = ("srp", "cost")
INTEGER_FIELDS = ("shelf_stock", "back_stock", "quantity_on_hand")
FLAG_FIELDS = ("discontinued", "manually_populated")
MAX_QUANTITY = 100_000_000


def split_stock_totals(total: int, old_back: int = 0) -> tuple[int, int]:
    """Return ``(shelf, back)`` for a stock total, allowing negative stock.

    A negative total (movement reported more units leaving than were on hand)
    is exposed as negative shelf stock with zero back stock, so the stock split
    always adds back up to ``quantity_on_hand``.
    """
    total = int(total)
    if total < 0:
        return total, 0
    back = min(max(0, int(old_back or 0)), total)
    return total - back, back


def coerce_flag(value, field: str = "discontinued") -> int:
    """Normalize a yes/no product flag (checkbox, 0/1, true/false) to 0 or 1."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return 1 if int(value) != 0 else 0
    text = str(value if value is not None else "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return 1
    if text in ("", "0", "false", "no", "off"):
        return 0
    label = {"discontinued": "Discontinued", "manually_populated": "Manually populated"}.get(field, field)
    raise ValueError(f"{label} must be yes or no")


def coerce_flag_safe(value, field: str = "discontinued") -> int:
    try:
        return coerce_flag(value, field)
    except ValueError:
        return 0


def csv_safe(value):
    """Neutralize spreadsheet formula prefixes before CSV export."""
    if isinstance(value, str) and value and (
            value[0] in "=+-@\t\r" or value.lstrip()[:1] in "=+-@"):
        return "'" + value
    return value
ALL_FIELDS = ("upc", *TEXT_FIELDS, *PRICE_FIELDS, *INTEGER_FIELDS,
              *FLAG_FIELDS, "lookup_status", "lookup_sources", "last_scanned_at",
              "created_at", "updated_at")

# Columns a user may edit by hand from the product-details dialog.
EDITABLE_FIELDS = (*TEXT_FIELDS, *PRICE_FIELDS, *INTEGER_FIELDS, *FLAG_FIELDS)


# --------------------------------------------------------------------------
# Labeled databases (one SQLite file per label, e.g. one per store aisle)
# --------------------------------------------------------------------------

DATABASES_DIRNAME = "databases"
DEFAULT_DATABASE_LABEL = "default"


def slugify(label: str) -> str:
    """Turn a display label ('Canned Goods') into a filesystem-safe slug
    ('canned-goods'). Empty/garbage labels fall back to 'database'."""
    slug = re.sub(r"[^a-z0-9]+", "-", (label or "").strip().lower()).strip("-")
    return slug or "database"


def display_label(slug: str) -> str:
    """Display form of a slug: 'canned-goods' -> 'Canned Goods'."""
    words = [w for w in (slug or "").replace("-", " ").split() if w]
    if not words:
        return "Default"
    text = " ".join(words)
    return text[:1].upper() + text[1:]


class DatabaseRegistry:
    """Manages a folder of labeled inventory databases.

    Each label (e.g. a grocery-store aisle) maps to ``<slug>.db`` inside
    the folder. Opening a label that does not exist yet creates it.

    Special case: the 'default' label maps to a pre-existing legacy
    ``inventory.db`` next to the scripts when one is present, so existing
    single-database users keep their data and see it as 'Default'.
    """

    def __init__(self, base_dir=None):
        if base_dir is None:
            base_dir = default_databases_dir()
        self.base_dir = Path(base_dir)
        self.legacy_path = self.base_dir.parent / "inventory.db"

    # -- labels & paths ---------------------------------------------------
    @staticmethod
    def label_for_path(path) -> str:
        return display_label(Path(path).stem)

    def path_for(self, label: str) -> Path:
        return self.base_dir / f"{slugify(label)}.db"

    def exists(self, label: str) -> bool:
        if slugify(label) == DEFAULT_DATABASE_LABEL and self.legacy_path.is_file():
            return True
        return self.path_for(label).is_file()

    def list_labels(self) -> list[str]:
        """Display labels of existing database files, in saved order.

        Labels saved via set_order() come first, in that order; any other
        existing labels follow alphabetically (so a fresh install is sorted).
        """
        labels: list[str] = []
        if self.base_dir.is_dir():
            labels = [self.label_for_path(p)
                      for p in sorted(self.base_dir.glob("*.db"))]
        default_label = display_label(DEFAULT_DATABASE_LABEL)
        if self.legacy_path.is_file() and default_label not in labels:
            labels.append(default_label)
        existing = sorted(set(labels))
        by_slug = {slugify(lbl): lbl for lbl in existing}
        ordered: list[str] = []
        for saved in self._load_order():
            label = by_slug.get(slugify(saved))
            if label and label not in ordered:
                ordered.append(label)
        for label in existing:
            if label not in ordered:
                ordered.append(label)
        return ordered

    # -- ordering ---------------------------------------------------------
    @property
    def order_path(self) -> Path:
        return self.base_dir / "order.json"

    def _load_order(self) -> list[str]:
        try:
            data = json.loads(self.order_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, str)]

    def _save_order(self, labels: list[str]) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.order_path.write_text(json.dumps(labels, indent=2),
                                   encoding="utf-8")

    def set_order(self, labels: list[str]) -> None:
        """Persist the display order for the labeled databases."""
        seen: set[str] = set()
        normalized: list[str] = []
        for label in labels:
            slug = slugify(label)
            if slug in seen:
                continue
            seen.add(slug)
            normalized.append(display_label(slug))
        self._save_order(normalized)

    # -- opening ----------------------------------------------------------
    def open(self, label: str) -> InventoryDB:
        """Open (creating if needed) the database for a label."""
        if slugify(label) == DEFAULT_DATABASE_LABEL and self.legacy_path.is_file():
            return InventoryDB(str(self.legacy_path))
        self.base_dir.mkdir(parents=True, exist_ok=True)
        return InventoryDB(str(self.path_for(label)))

    def open_path(self, path) -> InventoryDB:
        """Open a database by explicit file path."""
        return InventoryDB(str(path))

    def default_db(self) -> InventoryDB:
        """The database to open when no label/path was requested."""
        return self.open(DEFAULT_DATABASE_LABEL)

    # -- deleting ---------------------------------------------------------
    def delete(self, label: str) -> tuple[bool, str]:
        """Delete a labeled database file (plus its SQLite -wal/-shm sidecars).

        The 'default' database is protected -- it is the catch-all / legacy
        location that holds the owner's main inventory. Deleting a label that
        does not exist is refused. Returns (success, human-readable message).
        Callers must close any open connection to the database first.
        """
        slug = slugify(label)
        shown = display_label(slug)
        if slug == DEFAULT_DATABASE_LABEL:
            return False, "The Default database is protected and cannot be deleted."
        path = self.path_for(label)
        if not path.is_file():
            return False, f"No database labeled '{shown}' exists."
        for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        order = self._load_order()
        if order:
            kept = [lbl for lbl in order if slugify(lbl) != slug]
            if kept != order:
                self._save_order(kept)
        return True, f"Deleted database '{shown}' ({path.name})."

    def rename(self, old_label: str, new_label: str) -> tuple[bool, str]:
        """Rename a labeled database file (moving -wal/-shm sidecars too).

        The 'default' database is protected, as are collisions with an
        existing label. Returns (success, human-readable message).
        Callers must close any open connection to the database first.
        """
        if not (new_label or "").strip():
            return False, "Enter a new label first."
        old_slug = slugify(old_label)
        new_slug = slugify(new_label)
        old_shown = display_label(old_slug)
        new_shown = display_label(new_slug)
        if old_slug == DEFAULT_DATABASE_LABEL:
            return False, "The Default database is protected and cannot be renamed."
        src = self.path_for(old_label)
        if not src.is_file():
            return False, f"No database labeled '{old_shown}' exists."
        if new_slug == old_slug:
            return False, f"The database is already labeled '{old_shown}'."
        dst = self.path_for(new_label)
        if dst.exists():
            return False, f"A database labeled '{new_shown}' already exists."
        for suffix in ("", "-wal", "-shm"):
            s = Path(str(src) + suffix)
            if s.exists():
                s.rename(Path(str(dst) + suffix))
        order = self._load_order()
        if order:
            updated = [new_shown if slugify(lbl) == old_slug else lbl
                       for lbl in order]
            if updated != order:
                self._save_order(updated)
        return True, f"Renamed '{old_shown}' to '{new_shown}' ({dst.name})."

    # -- copying ----------------------------------------------------------
    def copy_target(self, label: str) -> str:
        """Next free label for a copy: '<label> 2', '<label> 3', ...

        If the selected label is itself a numbered copy (e.g. 'Chips 2') and
        its base ('Chips') exists, numbering continues from the base, so
        copying 'Chips 2' gives 'Chips 3' rather than 'Chips 2 2'.
        """
        base = display_label(slugify(label))
        m = re.match(r"^(.*?)\s+\d+$", base)
        if m and m.group(1).strip() and self.exists(m.group(1).strip()):
            base = m.group(1).strip()
        n = 2
        while self.exists(f"{base} {n}"):
            n += 1
        return f"{base} {n}"

    def copy(self, label: str) -> tuple[bool, str]:
        """Clone a labeled database to the next free '<label> <n>' name.

        Uses SQLite's backup API so the copy is complete and consistent even
        if the source database is open in the GUI. The copy is placed right
        after the source in the saved order, when an order exists.
        Returns (success, human-readable message).
        """
        src_shown = display_label(slugify(label))
        if not self.exists(label):
            return False, f"No database labeled '{src_shown}' exists."
        src_path = (self.legacy_path
                    if slugify(label) == DEFAULT_DATABASE_LABEL
                    and self.legacy_path.is_file()
                    else self.path_for(label))
        target = self.copy_target(label)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        dst_path = self.path_for(target)
        src = sqlite3.connect(str(src_path))
        try:
            dst = sqlite3.connect(str(dst_path))
            try:
                src.backup(dst)
                try:
                    dst.execute("DELETE FROM edit_history")
                except sqlite3.Error:
                    pass
                dst.commit()
            finally:
                dst.close()
        finally:
            src.close()
        order = self._load_order()
        if order:
            idx = next((i for i, lbl in enumerate(order)
                        if slugify(lbl) == slugify(label)), None)
            if idx is not None and slugify(target) not in {
                    slugify(x) for x in order}:
                order.insert(idx + 1, target)
                self._save_order(order)
        return True, (f"Copied '{src_shown}' to '{target}' "
                      f"({dst_path.name}).")

    # -- reporting --------------------------------------------------------
    def total_stats(self) -> list[tuple[str, dict]]:
        """(label, stats) for every known database, for reporting."""
        out: list[tuple[str, dict]] = []
        for label in self.list_labels():
            db = self.open(label)
            try:
                out.append((label, db.stats()))
            finally:
                db.close()
        return out


class InventoryDB:
    """SQLite-backed inventory. Thread-safe enough for a desktop app:
    a lock serializes writes from the GUI thread and lookup workers."""

    def __init__(self, path: str = "inventory.db"):
        self.path = str(path)
        # RLock: record_scan() holds the lock while calling get().
        self._lock = threading.RLock()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        try:
            existing_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(products)").fetchall()}
            for col, ddl in (("rev", "INTEGER DEFAULT 0"),
                             ("created_by", "TEXT DEFAULT ''"),
                             ("updated_by", "TEXT DEFAULT ''")):
                if existing_cols and col not in existing_cols:
                    self.conn.execute(f"ALTER TABLE products ADD COLUMN {col} {ddl}")
            if existing_cols:
                self.conn.commit()
        except sqlite3.Error:
            pass
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        with self._lock:
            self.conn.execute(SCHEMA)
            self.conn.execute(PENDING_SCHEMA)
            for _stmt in EDIT_HISTORY_SCHEMA.strip().split(";"):
                if _stmt.strip():
                    self.conn.execute(_stmt)
            self._migrate_columns()
            self.conn.commit()

    # -- per-user undo history -------------------------------------------
    HISTORY_MAX_KEEP = 20

    def history_username(self) -> str:
        return str(getattr(self, "history_user", "") or desktop_history_user()).strip().lower()[:100]

    def history_actor(self) -> str:
        return str(getattr(self, "history_actor_name", "") or desktop_history_actor())[:80]

    def _history_changes(self, before: dict | None, after: dict | None,
                         fields=None) -> dict:
        fields = tuple(fields) if fields is not None else EDITABLE_FIELDS
        out = {}
        for field in fields:
            if field not in EDITABLE_FIELDS:
                continue
            b = before.get(field) if before else None
            a = after.get(field) if after else None
            if not self._history_values_equal(field, b, a):
                out[field] = {"before": b, "after": a}
        return out

    @staticmethod
    def _history_values_equal(field: str, a, b) -> bool:
        def norm(v):
            if field in PRICE_FIELDS:
                if v in (None, ""):
                    return None
                try:
                    return float(v)
                except (TypeError, ValueError):
                    return None
            if field in INTEGER_FIELDS:
                try:
                    return int(v or 0)
                except (TypeError, ValueError):
                    return 0
            if field in FLAG_FIELDS:
                try:
                    return coerce_flag(v, field)
                except ValueError:
                    return 0
            return "" if v is None else str(v)
        return norm(a) == norm(b)

    @staticmethod
    def _history_label(field: str) -> str:
        return {
            "title": "Title", "brand": "Brand", "vendor": "Vendor",
            "description": "Description", "category": "Category",
            "gpc_category": "GS1 category", "size": "Size",
            "image_url": "Image URL", "allergens": "Allergens",
            "ingredients": "Ingredients", "nutriments": "Nutrition",
            "srp": "SRP", "cost": "Cost",
            "quantity_on_hand": "Quantity", "shelf_stock": "Shelf stock",
            "back_stock": "Back stock", "discontinued": "Discontinued",
            "manually_populated": "Manually populated",
        }.get(field, field)

    @staticmethod
    def _history_value_text(value) -> str:
        if value is None or value == "":
            return "—"
        text = str(value)
        return text if len(text) <= 32 else text[:29] + "…"

    def _record_history_locked(self, action: str, target: str, summary: str,
                               before, after, changes: dict | None = None) -> None:
        self.conn.execute(
            "INSERT INTO edit_history (username, actor, action, target, summary, "
            "before_json, after_json, changes_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.history_username(), self.history_actor(),
                str(action)[:80], str(target)[:120], str(summary)[:400],
                "" if before is None else json.dumps(before, sort_keys=True, default=str),
                "" if after is None else json.dumps(after, sort_keys=True, default=str),
                json.dumps(changes or {}, sort_keys=True, default=str),
                self._now(),
            ),
        )
        self.conn.execute(
            "DELETE FROM edit_history WHERE username = ? AND id NOT IN "
            "(SELECT id FROM edit_history WHERE username = ? ORDER BY id DESC LIMIT ?)",
            (self.history_username(), self.history_username(), self.HISTORY_MAX_KEEP),
        )
        self.conn.commit()

    def _inventory_history_summary(self, kind: str, before: dict | None,
                                   after: dict | None, changes: dict, upc: str) -> str:
        title = ((after or {}).get("title") or (before or {}).get("title") or upc)
        bits = []
        for field, change in list((changes or {}).items())[:4]:
            if field in FLAG_FIELDS:
                def flag_text(v):
                    return "yes" if coerce_flag_safe(v, field) else "no"
                before_text = flag_text(change.get("before"))
                after_text = flag_text(change.get("after"))
            else:
                before_text = self._history_value_text(change.get("before"))
                after_text = self._history_value_text(change.get("after"))
            bits.append(f"{self._history_label(field)} "
                        f"{before_text} → {after_text}")
        if before is None:
            qty = (after or {}).get("quantity_on_hand", 0)
            return f"Added product {title} (UPC {upc}) · qty {qty}"
        if after is None:
            qty = (before or {}).get("quantity_on_hand", 0)
            return f"Deleted product {title} (UPC {upc}) · qty {qty}"
        label = {"quantity": "Quantity", "scan": "Scan", "edit": "Edit"}.get(kind, "Edit")
        return f"{label} · {title} (UPC {upc})" + (" — " + ", ".join(bits) if bits else "")

    def recent_edits(self, limit: int = 10, username: str | None = None) -> list[dict]:
        """Newest-first recent edits for the current desktop user."""
        username = (username or self.history_username()).strip().lower()
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, action, target, summary, actor, created_at, changes_json "
                "FROM edit_history WHERE username = ? ORDER BY id DESC LIMIT ?",
                (username, max(1, min(int(limit or 10), 20))),
            ).fetchall()
        out = []
        for row in rows:
            entry = dict(row)
            try:
                entry["changes"] = json.loads(entry.get("changes_json") or "{}")
            except ValueError:
                entry["changes"] = {}
            out.append(entry)
        return out

    def undo_history_entry(self, history_id: int, username: str | None = None) -> tuple[bool, str]:
        """Selectively undo one recent edit belonging to the current user."""
        username = (username or self.history_username()).strip().lower()
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM edit_history WHERE id = ? AND username = ?",
                (int(history_id), username),
            ).fetchone()
            if row is None:
                return False, "That edit is no longer available to undo (it may already be undone)."
            entry = dict(row)

            def parse(raw):
                if not raw:
                    return None
                try:
                    return json.loads(raw)
                except ValueError:
                    return None

            before = parse(entry.get("before_json"))
            after = parse(entry.get("after_json"))
            try:
                changes = json.loads(entry.get("changes_json") or "{}") or {}
            except ValueError:
                changes = {}
            target = str(entry.get("target") or "")

            if before is None:
                # Undo adding a new product (scan): delete it if still unchanged.
                current = self.get(target)
                if current is None:
                    return False, (f"Cannot undo this addition: product {target} is no longer "
                                   "in the database. Undo the newer deletion first.")
                after_row = after or {}
                for field in (*INTEGER_FIELDS, *FLAG_FIELDS):
                    if field not in after_row:
                        continue
                    if not self._history_values_equal(field, current.get(field), after_row.get(field)):
                        return False, (f"Cannot undo this addition: "
                                       f"{self._history_label(field)} is now {current.get(field)} "
                                       f"(was {after_row.get(field)} when added). "
                                       "Undo the newer change first.")
                if not self.delete(target, history=False):
                    return False, f"Could not remove product {target}."
                msg = f"Undid: {entry.get('summary') or entry.get('action')}."
            elif after is None:
                # Undo a deletion: restore the before snapshot.
                if self.get(target) is not None:
                    return False, (f"Cannot undo this deletion: a product with UPC {target} "
                                   "already exists. Undo the newer addition first.")
                if not isinstance(before, dict) or not self.restore_product(before):
                    return False, "Could not restore the deleted product snapshot."
                msg = f"Undid: {entry.get('summary') or entry.get('action')}."
            else:
                current = self.get(target)
                if current is None:
                    return False, (f"Cannot undo this edit: product {target} is no longer "
                                   "in the database. Undo the newer deletion first.")
                fields = [f for f in changes.keys() if f in EDITABLE_FIELDS]
                if not fields:
                    return False, "This history entry has no reversible field changes."
                conflicts = []
                for field in fields:
                    change = changes.get(field) or {}
                    recorded_after = change.get("after")
                    if not self._history_values_equal(field, current.get(field), recorded_after):
                        conflicts.append(
                            f"{self._history_label(field)} is now {self._history_value_text(current.get(field))} "
                            f"(was {self._history_value_text(recorded_after)})")
                if conflicts:
                    return False, ("Cannot undo this edit: " + "; ".join(conflicts[:4]) +
                                   " changed later. Undo the newer edit(s) first.")
                restore_fields = {}
                for field in fields:
                    change = changes.get(field) or {}
                    before_value = change.get("before")
                    if not self._history_values_equal(field, current.get(field), before_value):
                        restore_fields[field] = before_value
                if restore_fields:
                    try:
                        self.update_fields(target, restore_fields, history=False)
                    except ValueError as exc:
                        return False, f"Cannot undo this edit: {exc}"
                msg = f"Undid: {entry.get('summary') or entry.get('action')}."
            self.conn.execute("DELETE FROM edit_history WHERE id = ?", (int(history_id),))
            self.conn.commit()
        return True, msg

    def undo_history_entries(self, history_ids, username: str | None = None) -> tuple[bool, str]:
        """Undo several selected history entries newest-first.

        Returns (all_succeeded, message). Stops at the first conflict and
        reports how many succeeded so the caller can refresh the list.
        """
        ordered = sorted({int(h) for h in history_ids if str(h).strip()}, reverse=True)
        if not ordered:
            return False, "Select at least one edit to undo."
        succeeded = 0
        message = ""
        for history_id in ordered:
            ok, msg = self.undo_history_entry(history_id, username)
            if not ok:
                if succeeded:
                    return False, (f"Undid {succeeded} of {len(ordered)} selected change(s). "
                                   f"{msg}")
                return False, msg
            succeeded += 1
            message = msg
        if len(ordered) == 1:
            return True, message
        return True, f"Undid {succeeded} selected change(s)."

    def restore_product(self, rec: dict) -> bool:
        """Restore a full product snapshot (used when undoing a delete)."""
        if not isinstance(rec, dict) or not str(rec.get("upc") or "").strip():
            return False
        with self._lock:
            table_cols = {r[1] for r in self.conn.execute(
                "PRAGMA table_info(products)").fetchall()}
            cols = [c for c in rec.keys() if c in table_cols]
            if "upc" not in cols:
                cols.insert(0, "upc")
            vals = [rec.get(c) for c in cols]
            placeholders = ", ".join("?" for _ in cols)
            self.conn.execute(
                f"INSERT OR REPLACE INTO products ({', '.join(cols)}) VALUES ({placeholders})",
                vals,
            )
            self.conn.commit()
        return True

    # -- internal helpers -------------------------------------------------
    def _backup_before_field_migration(self) -> None:
        """Keep a one-time SQLite backup before dropping legacy columns."""
        if self.path == ":memory:":
            return
        src = Path(self.path)
        if not src.exists():
            return
        backup_dir = src.parent / "backups"
        backup_path = backup_dir / f"{src.stem}-pre-fields.db"
        if backup_path.exists():
            return
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            dest = sqlite3.connect(str(backup_path))
            try:
                self.conn.backup(dest)
            finally:
                dest.close()
        except (OSError, sqlite3.Error):
            pass

    def _migrate_columns(self) -> None:
        """Add/rename/drop columns introduced by the SRP/cost/stock schema."""
        cols = {row["name"] for row in
                self.conn.execute("PRAGMA table_info(products)")}
        legacy_names = ("manufacturer", "model", "color", "currency",
                        "lowest_price", "highest_price", "serving_size")
        legacy = any(name in cols for name in legacy_names)
        if legacy:
            self._backup_before_field_migration()
        if "manufacturer" in cols and "vendor" not in cols:
            self.conn.execute(
                "ALTER TABLE products RENAME COLUMN manufacturer TO vendor")
            cols.discard("manufacturer")
            cols.add("vendor")
        added_shelf = "shelf_stock" not in cols
        added_back = "back_stock" not in cols
        for col, ddl in (("vendor", "TEXT DEFAULT ''"),
                         ("gpc_category", "TEXT DEFAULT ''"),
                         ("srp", "REAL"), ("cost", "REAL"),
                         ("shelf_stock", "INTEGER DEFAULT 0"),
                         ("back_stock", "INTEGER DEFAULT 0")):
            if col not in cols:
                self.conn.execute(
                    f"ALTER TABLE products ADD COLUMN {col} {ddl}")
                cols.add(col)
        if "discontinued" not in cols:
            self.conn.execute(
                "ALTER TABLE products ADD COLUMN discontinued "
                "INTEGER NOT NULL DEFAULT 0")
            cols.add("discontinued")
        if "manually_populated" not in cols:
            self.conn.execute(
                "ALTER TABLE products ADD COLUMN manually_populated "
                "INTEGER NOT NULL DEFAULT 0")
            cols.add("manually_populated")
        if "lookup_attempted_at" not in cols:
            self.conn.execute(
                "ALTER TABLE products ADD COLUMN lookup_attempted_at "
                "TEXT DEFAULT ''")
            cols.add("lookup_attempted_at")
        if legacy and ("srp" in cols):
            if "highest_price" in cols and "lowest_price" in cols:
                self.conn.execute(
                    "UPDATE products SET srp = COALESCE(srp, highest_price, lowest_price) "
                    "WHERE srp IS NULL")
            elif "lowest_price" in cols:
                self.conn.execute(
                    "UPDATE products SET srp = COALESCE(srp, lowest_price) "
                    "WHERE srp IS NULL")
            elif "highest_price" in cols:
                self.conn.execute(
                    "UPDATE products SET srp = COALESCE(srp, highest_price) "
                    "WHERE srp IS NULL")
        if legacy or added_shelf or added_back:
            # Existing stock had no shelf/back split: put it all on the shelf
            # so shelf_stock + back_stock == quantity_on_hand.
            self.conn.execute(
                "UPDATE products SET shelf_stock = COALESCE(quantity_on_hand, 0), "
                "back_stock = 0")
        for col in ("color", "currency", "model", "highest_price",
                    "lowest_price", "serving_size"):
            if col in cols:
                self.conn.execute(f"ALTER TABLE products DROP COLUMN {col}")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    # -- writes -----------------------------------------------------------
    def record_scan(self, code: str, info: dict | None = None,
                    sources: list[str] | None = None,
                    quantity_delta: int = 1, history: bool = True) -> dict:
        """Insert or update one scanned code.

        Existing non-empty fields are never overwritten by empty lookup
        values, so re-scanning can't blank out good data. quantity_on_hand
        always moves by quantity_delta (default +1 per scan)."""
        now = self._now()
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM products WHERE upc = ?", (code,))
            row = cur.fetchone()
            before_row = dict(row) if row is not None else None
            if row is None:
                values = {f: "" for f in TEXT_FIELDS}
                values.update({k: v for k, v in (info or {}).items()
                               if k in TEXT_FIELDS and v})
                srp = (info or {}).get("srp")
                cost = (info or {}).get("cost")
                try:
                    srp = None if srp in (None, "") else float(srp)
                except (TypeError, ValueError):
                    srp = None
                try:
                    cost = None if cost in (None, "") else float(cost)
                except (TypeError, ValueError):
                    cost = None
                qty = int(quantity_delta or 0)
                cols = ("upc", *TEXT_FIELDS, "srp", "cost", "shelf_stock",
                        "back_stock", "lookup_status", "lookup_sources",
                        "quantity_on_hand", "last_scanned_at", "created_at",
                        "updated_at")
                vals = [code, *[values[f] for f in TEXT_FIELDS], srp, cost,
                        qty, 0, (info or {}).get("lookup_status", "not_found"),
                        ",".join(sources or []), qty, now, now, now]
                self.conn.execute(
                    f"INSERT INTO products ({', '.join(cols)}) "
                    f"VALUES ({','.join('?' for _ in cols)})", vals)
            else:
                sets = ["last_scanned_at = ?", "updated_at = ?"]
                params: list = [now, now]
                for field in TEXT_FIELDS:
                    val = (info or {}).get(field)
                    if val:
                        sets.append(f"{field} = ?")
                        params.append(val)
                for field in PRICE_FIELDS:
                    val = (info or {}).get(field)
                    if val not in (None, ""):
                        try:
                            sets.append(f"{field} = ?")
                            params.append(float(val))
                        except (TypeError, ValueError):
                            pass
                if quantity_delta:
                    old_qty = int(row["quantity_on_hand"] or 0)
                    old_shelf = int(row["shelf_stock"] or 0)
                    old_back = int(row["back_stock"] or 0)
                    new_total = old_qty + quantity_delta
                    if new_total < 0:
                        new_shelf, new_back = split_stock_totals(new_total, 0)
                    elif old_shelf + old_back == old_qty:
                        if quantity_delta >= 0:
                            new_shelf = old_shelf + quantity_delta
                            new_back = old_back
                        else:
                            reduce = -quantity_delta
                            take = min(old_shelf, reduce)
                            new_shelf = old_shelf - take
                            new_back = max(0, old_back - (reduce - take))
                        if new_shelf + new_back != new_total:
                            new_shelf, new_back = split_stock_totals(new_total, new_back)
                    else:
                        new_shelf, new_back = split_stock_totals(new_total, old_back)
                    sets.extend(["quantity_on_hand = ?", "shelf_stock = ?",
                                 "back_stock = ?"])
                    params.extend([new_total, new_shelf, new_back])
                status = (info or {}).get("lookup_status")
                if status:
                    sets.append("lookup_status = ?")
                    params.append(status)
                if sources:
                    sets.append("lookup_sources = ?")
                    params.append(",".join(sources))
                params.append(code)
                self.conn.execute(
                    f"UPDATE products SET {', '.join(sets)} WHERE upc = ?",
                    params)
            self.conn.commit()
            after_row = self.get(code) or {}
            if history:
                if before_row is None:
                    self._record_history_locked(
                        "scan", code,
                        self._inventory_history_summary("scan", None, after_row, {}, code),
                        None, after_row, {},
                    )
                else:
                    changes = self._history_changes(before_row, after_row)
                    if changes:
                        only_qty = all(f in INTEGER_FIELDS for f in changes)
                        kind = "quantity" if only_qty else "edit"
                        self._record_history_locked(
                            kind, code,
                            self._inventory_history_summary(kind, before_row, after_row, changes, code),
                            before_row, after_row, changes,
                        )
            return after_row

    # -- persistent per-database lookup queue -----------------------------
    def queue_lookup(self, code: str) -> bool:
        """Mark a UPC as awaiting an online lookup (idempotent)."""
        now = self._now()
        with self._lock:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO pending_lookups (upc, queued_at) VALUES (?, ?)",
                (code, now))
            self.conn.commit()
            return cur.rowcount > 0

    def mark_lookup_attempted(self, code: str) -> None:
        """Record that this UPC's online lookup finished (found or not)."""
        with self._lock:
            self.conn.execute(
                "UPDATE products SET lookup_attempted_at = ? WHERE upc = ?",
                (self._now(), code))
            self.conn.commit()

    def dequeue_lookup(self, code: str) -> bool:
        """Remove a UPC from this database's pending lookup queue."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM pending_lookups WHERE upc = ?", (code,))
            self.conn.commit()
            return cur.rowcount > 0

    def pending_lookups(self) -> list[str]:
        """UPCs waiting for lookup in this database, oldest first."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT upc FROM pending_lookups ORDER BY id").fetchall()
        return [row["upc"] for row in rows]

    def clear_pending_lookups(self) -> int:
        with self._lock:
            cur = self.conn.execute("DELETE FROM pending_lookups")
            self.conn.commit()
            return max(0, cur.rowcount)

    def import_product(self, rec: dict, overwrite: bool = False) -> str:
        """Import a product row from a cloud export (additive by default).

        Returns 'added', 'updated' (overwrite=True), or 'skipped' when the
        UPC already exists and overwrite is False. Preserves all lookup
        metadata, quantities and timestamps from the import record.
        """
        code = str(rec.get("upc") or "").strip()
        if not code:
            return "skipped"
        with self._lock:
            exists = self.conn.execute(
                "SELECT 1 FROM products WHERE upc = ?", (code,)).fetchone()
            if exists and not overwrite:
                return "skipped"
            cols_list = list(ALL_FIELDS) + ["rev", "created_by", "updated_by"]
            vals: list = []
            qty_fallback = int(rec.get("quantity_on_hand") or 0)
            srp_raw = rec.get("srp")
            if srp_raw in (None, "") and rec.get("highest_price") not in (None, ""):
                srp_raw = rec.get("highest_price")
            if srp_raw in (None, "") and rec.get("lowest_price") not in (None, ""):
                srp_raw = rec.get("lowest_price")
            for field in ALL_FIELDS:
                v = rec.get(field)
                if field == "upc":
                    vals.append(code)
                elif field in PRICE_FIELDS:
                    raw = srp_raw if field == "srp" else v
                    if raw is None or raw == "":
                        vals.append(None)
                    else:
                        try:
                            vals.append(float(raw))
                        except (TypeError, ValueError):
                            vals.append(None)
                elif field in INTEGER_FIELDS:
                    if field == "shelf_stock" and ("shelf_stock" not in rec or v is None):
                        vals.append(qty_fallback)
                    elif field == "back_stock" and ("back_stock" not in rec or v is None):
                        vals.append(0)
                    else:
                        try:
                            vals.append(int(v or 0))
                        except (TypeError, ValueError):
                            vals.append(0)
                elif field in FLAG_FIELDS:
                    vals.append(coerce_flag_safe(v, field))
                elif field == "lookup_status":
                    vals.append("found" if v == "found" else "not_found")
                else:
                    vals.append("" if v is None else str(v))
            try:
                vals.append(int(rec.get("rev") or 0))
            except (TypeError, ValueError):
                vals.append(0)
            vals.append("" if rec.get("created_by") is None else str(rec.get("created_by")))
            vals.append("" if rec.get("updated_by") is None else str(rec.get("updated_by")))
            cols = ", ".join(cols_list)
            placeholders = ", ".join("?" for _ in cols_list)
            if overwrite:
                updates = ", ".join(f"{f} = excluded.{f}" for f in cols_list if f != "upc")
                sql = (f"INSERT INTO products ({cols}) VALUES ({placeholders}) "
                       f"ON CONFLICT(upc) DO UPDATE SET {updates}")
            else:
                sql = f"INSERT OR IGNORE INTO products ({cols}) VALUES ({placeholders})"
            self.conn.execute(sql, vals)
            self.conn.commit()
        if exists:
            return "updated"
        return "added"

    def update_cloud_meta(self, code: str, rev: int,
                          created_by: str | None = None,
                          updated_by: str | None = None) -> bool:
        """Record the cloud revision (and attribution) on a local row.

        Content fields and quantities are untouched; this only marks the row
        as cloud-tracked so background auto-pull can refresh it later when
        the cloud copy changes. Returns True when the row exists.
        """
        sets = ["rev = ?"]
        params: list = [int(rev or 0)]
        if created_by is not None:
            sets.append("created_by = ?")
            params.append(str(created_by))
        if updated_by is not None:
            sets.append("updated_by = ?")
            params.append(str(updated_by))
        with self._lock:
            cur = self.conn.execute(
                f"UPDATE products SET {', '.join(sets)} WHERE upc = ?",
                [*params, code])
            self.conn.commit()
            return cur.rowcount > 0

    def replace_products(self, rows: list[dict]) -> int:
        """Replace all products with imported cloud rows (mirror refresh)."""
        with self._lock:
            self.conn.execute("DELETE FROM products")
            self.conn.execute("DELETE FROM pending_lookups")
            self.conn.commit()
        count = 0
        for rec in rows:
            if self.import_product(rec, overwrite=True) in ("added", "updated"):
                count += 1
        return count

    def set_quantity(self, code: str, quantity: int, history: bool = True) -> None:
        try:
            new_total = int(quantity)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Quantity must be a whole number")
        if new_total > MAX_QUANTITY:
            raise ValueError(f"Quantity is too large (max {MAX_QUANTITY:,})")
        if new_total < -MAX_QUANTITY:
            raise ValueError(f"Quantity is too small (min -{MAX_QUANTITY:,})")
        with self._lock:
            before = self.get(code)
            row = self.conn.execute(
                "SELECT back_stock FROM products WHERE upc = ?", (code,)).fetchone()
            old_back = max(0, int((row["back_stock"] if row else 0) or 0))
            new_shelf, new_back = split_stock_totals(new_total, old_back)
            self.conn.execute(
                "UPDATE products SET quantity_on_hand = ?, shelf_stock = ?, "
                "back_stock = ?, updated_at = ? WHERE upc = ?",
                (new_total, new_shelf, new_back, self._now(), code))
            self.conn.commit()
            after = self.get(code)
            if history and before and after:
                changes = self._history_changes(before, after, INTEGER_FIELDS)
                if changes:
                    self._record_history_locked(
                        "quantity", code,
                        self._inventory_history_summary("quantity", before, after, changes, code),
                        before, after, changes,
                    )

    def delete(self, code: str, history: bool = True) -> bool:
        with self._lock:
            before = self.get(code)
            self.conn.execute(
                "DELETE FROM pending_lookups WHERE upc = ?", (code,))
            cur = self.conn.execute(
                "DELETE FROM products WHERE upc = ?", (code,))
            self.conn.commit()
            if cur.rowcount > 0 and history and before:
                self._record_history_locked(
                    "delete", code,
                    self._inventory_history_summary("delete", before, None, {}, code),
                    before, None, {},
                )
            return cur.rowcount > 0

    def clear_all(self) -> int:
        """Delete every product row + pending lookups (the database is kept).

        Returns the number of entries removed. Also clears this database's
        recent-edit history, since none of those rows remain to undo.
        """
        with self._lock:
            self.conn.execute("DELETE FROM pending_lookups")
            cur = self.conn.execute("DELETE FROM products")
            self.conn.execute("DELETE FROM edit_history")
            self.conn.commit()
            return max(0, cur.rowcount)

    def update_fields(self, code: str, fields: dict,
                      base_fields: dict | None = None,
                      history: bool = True) -> dict | None:
        """Update manually edited fields for one product row.

        ``base_fields`` is optional client-side concurrency metadata used by
        cloud-aware subclasses; the plain SQLite database ignores it.

        Unlike record_scan(), an explicit empty text value clears the field
        (the user meant it). Price fields accept None/blank for 'unset';
        quantity fields accept whole numbers including negative stock (to
        expose over-sold / bad movement numbers). Unknown or read-only keys
        are ignored. Returns the updated row, or None if the UPC is not in
        the database. Raises ValueError for bad numbers.
        """
        updates: dict = {}
        for key, value in fields.items():
            if key not in EDITABLE_FIELDS:
                continue
            if key in PRICE_FIELDS:
                if value is None or str(value).strip() == "":
                    updates[key] = None
                else:
                    try:
                        price = float(value)
                    except (TypeError, ValueError):
                        raise ValueError(
                            f"{'SRP' if key == 'srp' else 'Cost'} must be a number")
                    if price < 0:
                        raise ValueError(
                            f"{'SRP' if key == 'srp' else 'Cost'} cannot be negative")
                    updates[key] = price
            elif key in FLAG_FIELDS:
                try:
                    updates[key] = coerce_flag(value, key)
                except ValueError as exc:
                    raise ValueError(str(exc))
            elif key in INTEGER_FIELDS:
                raw = str(value if value is not None else "").strip()
                if raw == "" and key in ("shelf_stock", "back_stock"):
                    n = 0
                else:
                    try:
                        n = int(raw)
                    except (TypeError, ValueError, OverflowError):
                        label = {"quantity_on_hand": "quantity on hand",
                                 "shelf_stock": "shelf stock",
                                 "back_stock": "back stock"}[key]
                        raise ValueError(f"{label} must be a whole number")
                label = {"quantity_on_hand": "quantity on hand",
                         "shelf_stock": "shelf stock",
                         "back_stock": "back stock"}[key]
                if n > MAX_QUANTITY:
                    raise ValueError(f"{label} is too large (max {MAX_QUANTITY:,})")
                if n < -MAX_QUANTITY:
                    raise ValueError(f"{label} is too small (min -{MAX_QUANTITY:,})")
                updates[key] = n
            else:
                updates[key] = "" if value is None else str(value)
        with self._lock:
            if self.get(code) is None:
                return None
            before = self.get(code)
            field_keys = [k for k in updates if k in EDITABLE_FIELDS]
            if updates:
                updates["updated_at"] = self._now()
                sets = ", ".join(f"{col} = ?" for col in updates)
                self.conn.execute(
                    f"UPDATE products SET {sets} WHERE upc = ?",
                    [*updates.values(), code])
                self.conn.commit()
            after = self.get(code)
            if history and before and after and field_keys:
                changes = self._history_changes(before, after, field_keys)
                if changes:
                    kind = ("quantity" if all(f in INTEGER_FIELDS for f in changes)
                            else "edit")
                    self._record_history_locked(
                        kind, code,
                        self._inventory_history_summary(kind, before, after, changes, code),
                        before, after, changes,
                    )
            return after

    def products_in_category(self, category: str) -> list[dict]:
        """All product rows whose category matches case-insensitively."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM products WHERE lower(category) = lower(?) "
                "ORDER BY upc", (category or "",)).fetchall()
        return [dict(r) for r in rows]

    def category_counts(self) -> dict[str, int]:
        """Product counts per non-empty category (case preserved from rows)."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT category, COUNT(*) AS count FROM products "
                "WHERE COALESCE(category, '') <> '' GROUP BY category"
            ).fetchall()
        return {str(r["category"]): int(r["count"] or 0) for r in rows}

    # -- reads ------------------------------------------------------------
    def get(self, code: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM products WHERE upc = ?", (code,)).fetchone()
        return dict(row) if row else None

    def search(self, query: str = "", limit: int = 500) -> list[dict]:
        """Substring search across upc/title/brand/category/GS1 category.
        Empty query returns the most recently scanned products first."""
        like = f"%{query.strip()}%"
        with self._lock:
            if query.strip():
                rows = self.conn.execute(
                    """SELECT * FROM products
                       WHERE upc LIKE ? OR title LIKE ? OR brand LIKE ?
                          OR category LIKE ? OR gpc_category LIKE ?
                       ORDER BY last_scanned_at DESC LIMIT ?""",
                    (like, like, like, like, like, limit)).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM products ORDER BY last_scanned_at DESC "
                    "LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def all_products(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM products ORDER BY upc").fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        with self._lock:
            total, found, qty = self.conn.execute(
                """SELECT COUNT(*),
                          COALESCE(SUM(CASE
                              WHEN LOWER(TRIM(COALESCE(lookup_status, ''))) = 'found'
                                OR LOWER(TRIM(CAST(manually_populated AS TEXT)))
                                   IN ('1', 'true', 'yes', 'on')
                                OR (TYPEOF(manually_populated) IN ('integer', 'real')
                                    AND manually_populated <> 0)
                              THEN 1 ELSE 0 END), 0),
                          COALESCE(SUM(quantity_on_hand), 0)
                   FROM products""").fetchone()
        return {"products": total, "identified": found, "units": qty}

    def close(self) -> None:
        with self._lock:
            self.conn.close()


if __name__ == "__main__":  # quick smoke test: python inventory_db.py <upc>
    import sys
    code = sys.argv[1] if len(sys.argv) > 1 else "012000161155"
    info, hits = lookup_and_report(code)
    print("valid GTIN:", is_valid_gtin(code), "| providers:", hits)
    for k in ("title", "brand", "vendor", "size", "srp", "cost"):
        print(f"  {k}: {info.get(k)!r}")
