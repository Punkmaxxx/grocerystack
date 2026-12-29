"""Normalisation of dirty CoPOS / vendor data and local product data.

Key ideas
---------
* Every barcode-like code is reduced to a canonical key so that
  ``012000161155``, ``0012000161155`` and ``00012000161155`` (leading-zero
  variants of the same GTIN) match each other, while PLUs (``.1001`` or short
  numeric codes) and free-form codes stay distinct.
* Supplier suffixes such as ``0005844977198-2`` (base UPC + pack count) are
  split into the base code and a pack hint instead of poisoning the match.
* Text, money, dates and Y/N flags from spreadsheets are coerced tolerantly.
"""

from __future__ import annotations

import re
import unicodedata

GTIN_LENGTHS = (8, 12, 13, 14)

_PACK_SUFFIX_RE = re.compile(r"^(\d{8,14})\s*[-/]\s*(\d{1,3})$")
_NUM_CLEAN_RE = re.compile(r"[^0-9.\-]")

Y_TRUE = {"y", "yes", "true", "t", "1"}
Y_FALSE = {"n", "no", "false", "f", "0"}


# ---------------------------------------------------------------------------
# GTIN / code handling
# ---------------------------------------------------------------------------
def digits_only(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def gtin_check_digit(body: str) -> str:
    """Standard GS1 check digit for a code body (without check digit)."""
    total = 0
    for i, ch in enumerate(reversed(body)):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return str((10 - total % 10) % 10)


def gtin_valid(code) -> bool:
    d = digits_only(code)
    if len(d) not in GTIN_LENGTHS:
        return False
    return d[-1] == gtin_check_digit(d[:-1])


def make_gtin(prefix: str, length: int = 12) -> str:
    """Build a code of ``length`` digits with a valid check digit."""
    body = digits_only(prefix)[: length - 1].ljust(length - 1, "0")
    return body + gtin_check_digit(body)


def split_pack_suffix(raw) -> tuple[str, str]:
    """Return (base_code, pack_suffix) for vendor codes like ``UPC-2``."""
    s = clean_text(raw)
    m = _PACK_SUFFIX_RE.match(s)
    if m:
        return m.group(1), m.group(2)
    return s, ""


def plu_number(raw) -> str:
    d = digits_only(raw)
    return d.lstrip("0") or ("0" if d else "")


def canonical_code(raw) -> str:
    """Normalise a UPC/EAN/PLU/free-form code into a stable match key.

    * GTIN-shaped values (8-14 digits) -> 14-digit zero-padded GTIN key.
    * Short pure numbers (1-7 digits) and ``.PLU`` values -> ``PLU:<digits>``.
    * Anything else -> ``RAW:<UPPER-TRIMMED>`` (empty -> ``""``).
    """
    s = clean_text(raw)
    if not s:
        return ""
    base, _suffix = split_pack_suffix(s)
    # PLU notation: ".1001" or "plu 1001" / "plu:1001"
    m = re.match(r"^(?:\.|plu\s*[:#]?\s*)(\d{1,7})$", base, re.I)
    if m:
        return "PLU:" + (m.group(1).lstrip("0") or "0")
    if re.fullmatch(r"\d+", base):
        d = base
        if 8 <= len(d) <= 14:
            return d.zfill(14)
        if 1 <= len(d) <= 7:
            return "PLU:" + (d.lstrip("0") or "0")
        if len(d) > 14:
            # GS1 data with add-on / overweight prefix: take the first 14 digits
            return d[:14].zfill(14)
    return "RAW:" + base.upper()


def is_gtin_key(key: str) -> bool:
    return bool(key) and len(key) == 14 and key.isdigit()


def display_upc(raw) -> str:
    """Human/CoPOS-facing code: strip pack suffix and surrounding noise."""
    s, _ = split_pack_suffix(raw)
    s = clean_text(s)
    if re.fullmatch(r"[.]\d{1,7}", s):
        return s
    d = digits_only(s)
    if d and re.fullmatch(r"[\d\s\-]+", s):
        return d
    return s


_ZERO_PADDED_PLU_RE = re.compile(r"^0{5,}\d+$")


def is_zero_padded_plu(raw) -> bool:
    """True for PLU-style UPCs padded with at least five leading zeros."""
    s = clean_text(raw).replace("'", "")
    base, _ = split_pack_suffix(s)
    return bool(_ZERO_PADDED_PLU_RE.fullmatch(base))


def plu_crosscheck_candidates(raw) -> list[str]:
    """Possible PLU translations for a zero-padded UPC (5+ leading zeros).

    Handles codes like ``000000050128`` where CoPOS stores the PLU ``50128``
    (or a shorter last-3/4/5/6-digit form such as ``128``/``0128``), plus
    scale-style codes whose significant part carries one trailing check/
    sequence digit after the PLU: ``000000800235`` -> ``80023`` and
    ``000000506670`` -> ``50667`` (significant lengths 4, 6 or 8 drop the
    final digit).  Returns candidates ordered from most specific to least
    specific, including bare and local ``.PLU`` forms.  Only active for
    numeric codes with at least five leading zeros so normal GTINs are
    untouched; callers use these as a fallback after normal matches.
    """
    s = clean_text(raw).replace("'", "")
    base, _ = split_pack_suffix(s)
    if not _ZERO_PADDED_PLU_RE.fullmatch(base):
        return []
    out: list[str] = []

    def add(value):
        value = clean_text(value)
        if value and value not in out:
            out.append(value)

    stripped = base.lstrip("0")
    if stripped and len(stripped) in (4, 6, 8):
        prefix = stripped[:-1]
        if prefix and 1 <= len(prefix) <= 7:
            add(prefix)
            add("." + prefix)
    for n in (6, 5, 4, 3):
        if len(base) < n:
            continue
        suffix = base[-n:]
        digits = suffix.lstrip("0") or "0"
        for candidate in (digits, suffix, "." + digits, "." + suffix):
            add(candidate)
    if stripped and 1 <= len(stripped) <= 7:
        add(stripped)
        add("." + stripped)
    return out


def plu_crosscheck_plu_keys(raw) -> list[str]:
    """Canonical ``PLU:<n>`` keys derived from zero-padded UPC cross-check candidates."""
    keys: list[str] = []
    for candidate in plu_crosscheck_candidates(raw):
        if re.fullmatch(r"\.?\d{1,7}", candidate):
            key = canonical_code(candidate)
            if key.startswith("PLU:") and key not in keys:
                keys.append(key)
    return keys


# ---------------------------------------------------------------------------
# Text / numbers / dates / flags
# ---------------------------------------------------------------------------
def clean_text(value) -> str:
    if value is None:
        return ""
    s = str(value)
    s = s.replace("\u00a0", " ").replace("\u200b", "")
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"[\t\r\n]+", " ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()


def clean_description(value) -> str:
    s = clean_text(value)
    return s.strip(" -_*#~|")


def parse_number(value) -> float | None:
    """Parse ``"$1,234.50"``, ``"(2.50)"``, ``"33%"``, blanks -> float/None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = clean_text(value)
    if not s or s in {"-", "--", "N/A", "n/a"}:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace("$", "").replace(",", "").replace("%", "").strip()
    s = _NUM_CLEAN_RE.sub("", s)
    if s in ("", "-", ".", "-."):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def parse_yn(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
    s = clean_text(value).lower()
    if s in Y_TRUE:
        return True
    if s in Y_FALSE:
        return False
    return default


def yn(value, default: str = "N") -> str:
    s = clean_text(value).lower()
    if s in Y_TRUE:
        return "Y"
    if s in Y_FALSE:
        return "N"
    return default


_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})")


def parse_date_iso(value) -> str:
    """Coerce common spreadsheet/CoPOS date spellings to ``YYYY-MM-DD``."""
    s = clean_text(value)
    if not s:
        return ""
    m = _ISO_RE.match(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}" if 1 <= mo <= 12 and 1 <= d <= 31 else ""
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2}|\d{4})(?:[ T].*)?", s)
    if m:
        mo, d, y = int(m.group(1)), int(m.group(2)), m.group(3)
        yr = int(y)
        if len(y) == 2:
            yr = 2000 + yr if yr < 80 else 1900 + yr
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{yr:04d}-{mo:02d}-{d:02d}"
        return ""
    # compact YYYYMMDD
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return ""


def format_date_us(iso: str) -> str:
    s = parse_date_iso(iso)
    if not s:
        return ""
    y, m, d = s.split("-")
    return f"{m}/{d}/{y}"


# ---------------------------------------------------------------------------
# CoPOS field derivation
# ---------------------------------------------------------------------------
_BRAND_BAD_CHARS = re.compile(r"[^A-Z0-9]")


def brand_code(brand) -> str:
    """Derive a short CoPOS brand code (A-Z0-9, <= 6 chars)."""
    s = clean_text(brand).upper()
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    alnum = _BRAND_BAD_CHARS.sub("", s)
    return alnum[:6]


def receipt_description(description, maxlen: int = 30) -> str:
    s = clean_description(description).upper()
    s = re.sub(r"\s{2,}", " ", s)
    return s[:maxlen].strip()


def category_code_for(name: str, taken: set[str] | None = None, maxlen: int = 8) -> str:
    """Deterministic <=8-char uppercase code for a category name, made unique."""
    taken = set(taken or ())
    s = clean_text(name).upper()
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    words = [w for w in re.split(r"[^A-Z0-9]+", s) if w and w not in {"AND", "THE", "OF", "A"}]
    if not words:
        base = "CAT"
    elif len(words) == 1:
        base = words[0][:maxlen]
    else:
        joined = "".join(words)
        base = joined[:maxlen]
    base = base[:maxlen] or "CAT"
    code = base
    n = 2
    while code in taken:
        suffix = str(n)
        code = base[: maxlen - len(suffix)] + suffix
        n += 1
    return code


def category_description(name: str, maxlen: int = 30) -> str:
    s = clean_text(name)
    # light title-casing of ALL-CAPS names while preserving existing mixed case
    if s and s == s.upper() and any(c.isalpha() for c in s):
        s = s.title()
    return s[:maxlen].strip()


_RW_KEYWORDS = ("produce", "bulk", "meat", "seafood", "deli", "bakery", "floral")


def guess_random_weight(category_name: str) -> bool:
    c = clean_text(category_name).lower()
    return any(k in c for k in _RW_KEYWORDS)


def clean_size(value) -> str:
    s = clean_text(value)
    s = re.sub(r"\s{2,}", " ", s)
    return s[:20].strip()


def split_keywords(*parts: str, limit: int = 7) -> list[str]:
    """Build up to ``limit`` distinct keyword tokens from text parts."""
    words: list[str] = []
    for part in parts:
        for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9'&.\-]+", part or ""):
            w = w.strip(".,-").lower()
            if len(w) >= 3 and w not in words:
                words.append(w)
                if len(words) >= limit:
                    return words
    return words
