"""Inventory data-quality analysis + non-destructive enrichment helpers.

Pure Python (no Tk, no network) so the report and preview builders are easy to
test and reuse from the desktop GUI and CLI.  The same rules are implemented
for the web Worker in ``spoilage-tracker/web/src/data_quality.js``.

Core guarantees:
  * reports are read-only; nothing is ever deleted automatically;
  * enrichment proposes values ONLY for empty target fields — existing values
    are never overwritten;
  * preview proposals are re-checked against the target row at apply time, so
    a value filled by another employee in the meantime is skipped, not clobbered.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

ENRICH_FIELDS = ("vendor", "cost", "category", "srp", "title", "brand", "size", "description")
MISSING_FIELDS = ("vendor", "cost", "category")
PRICE_FIELDS = {"cost", "srp"}
FIELD_LABELS = {
    "vendor": "Vendor", "cost": "Cost", "category": "Category", "srp": "SRP",
    "title": "Title", "brand": "Brand", "size": "Size", "description": "Description",
}
COMPACT_FIELDS = (
    "db_slug", "db_label", "upc", "title", "brand", "vendor", "category", "size",
    "srp", "cost", "quantity_on_hand", "shelf_stock", "back_stock",
    "lookup_status", "rev", "updated_at",
)


def is_empty_value(value: Any, field: str = "") -> bool:
    """True when a field has no usable value (never overwrite existing data)."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if field in PRICE_FIELDS:
        return False
    return False


def gs1_check(code: Any) -> dict:
    """Validate a UPC/EAN/GTIN code and return a structured reasoning dict."""
    raw = "" if code is None else str(code).strip()
    if not raw:
        return {"valid": False, "reason": "empty code", "format": "", "gtin14": "", "expected": None}
    if not raw.isdigit():
        return {"valid": False, "reason": "non-numeric code (PLU or text)", "format": "",
                "gtin14": "", "expected": None}
    if not 8 <= len(raw) <= 14:
        return {"valid": False, "reason": "length must be 8-14 digits", "format": "",
                "gtin14": "", "expected": None}
    total = sum(int(ch) * (3 if i % 2 == 0 else 1)
                for i, ch in enumerate(reversed(raw[:-1])))
    expected = (10 - total % 10) % 10
    actual = int(raw[-1])
    fmt_name = {8: "EAN-8", 12: "UPC-A", 13: "EAN-13", 14: "GTIN-14"}.get(len(raw), f"GTIN-{len(raw)}")
    gtin14 = raw.rjust(14, "0")[-14:]
    if actual != expected:
        return {"valid": False, "reason": f"check digit mismatch (expected {expected})",
                "format": fmt_name, "gtin14": gtin14, "expected": expected}
    return {"valid": True, "reason": "", "format": fmt_name, "gtin14": gtin14, "expected": expected}


def gtin_valid(code: Any) -> bool:
    return bool(gs1_check(code)["valid"])


def _row_db_slug(row: dict) -> str:
    return str(row.get("db_slug") or row.get("_db_slug") or "").strip()


def _row_db_label(row: dict, labels: dict[str, str] | None = None) -> str:
    slug = _row_db_slug(row)
    explicit = row.get("db_label") or row.get("_db_label")
    if explicit:
        return str(explicit)
    if labels and slug in labels:
        return str(labels[slug])
    return slug


def compact_row(row: dict, labels: dict[str, str] | None = None) -> dict:
    out = {k: row.get(k) for k in COMPACT_FIELDS if k not in ("db_slug", "db_label")}
    out["db_slug"] = _row_db_slug(row)
    out["db_label"] = _row_db_label(row, labels)
    out["upc"] = str(row.get("upc") or "").strip()
    for k in ("title", "brand", "vendor", "category", "size", "lookup_status", "updated_at"):
        out[k] = "" if row.get(k) is None else str(row.get(k))
    for k in ("srp", "cost"):
        v = row.get(k)
        if v is None or (isinstance(v, str) and not v.strip()):
            out[k] = None
        else:
            try:
                out[k] = float(v)
            except (TypeError, ValueError):
                out[k] = None
    for k in ("quantity_on_hand", "shelf_stock", "back_stock", "rev"):
        try:
            out[k] = int(row.get(k) or 0)
        except (TypeError, ValueError):
            out[k] = 0
    return out


def make_row_key(row: dict) -> tuple[str, str]:
    return (_row_db_slug(row), str(row.get("upc") or "").strip())


def choose_duplicate_keeper(rows: list[dict]) -> str:
    """Pick the default keeper for a duplicate group.

    Prefer a real aisle database over ``default`` (Default is the staging
    database, not automatically the keeper); among aisles prefer a stocked
    row, then the most complete metadata, then the higher quantity.  Rows are
    sorted by label first, so exact ties pick the first label deterministically.
    """
    if not rows:
        return ""
    def score(r: dict) -> tuple[int, int, int, int]:
        slug = str(r.get("db_slug") or "").strip().lower()
        nondefault = 0 if slug == "default" else 1
        try:
            stock = int(r.get("quantity_on_hand") or 0)
        except (TypeError, ValueError):
            stock = 0
        filled = sum(1 for f in ("title", "brand", "vendor", "category", "size")
                     if str(r.get(f) or "").strip())
        filled += 1 if r.get("srp") is not None else 0
        filled += 1 if r.get("cost") is not None else 0
        return (nondefault, 1 if stock > 0 else 0, filled, stock)
    return str(max(rows, key=score).get("db_slug") or "")


def analyze_products(rows: Iterable[dict], labels: dict[str, str] | None = None) -> dict:
    """Build duplicate / missing-field / GS1 reports for active products."""
    all_rows = list(rows or [])
    labels = dict(labels or {})
    by_upc: dict[str, list[dict]] = {}
    missing = {f: [] for f in MISSING_FIELDS}
    invalid: list[dict] = []
    dbs: set[str] = set()
    for raw in all_rows:
        slug = _row_db_slug(raw)
        if slug:
            dbs.add(slug)
        upc = str(raw.get("upc") or "").strip()
        by_upc.setdefault(upc, []).append(raw)
        compact = compact_row(raw, labels)
        for field in MISSING_FIELDS:
            if is_empty_value(raw.get(field), field):
                missing[field].append(compact)
        check = gs1_check(upc)
        if not check["valid"]:
            invalid.append({**compact, "gs1": check})
    duplicates: list[dict] = []
    for upc, group in by_upc.items():
        slugs = {_row_db_slug(r) for r in group if _row_db_slug(r)}
        if len(slugs) < 2:
            continue
        rows_c = sorted((compact_row(r, labels) for r in group),
                        key=lambda r: (r["db_label"].lower(), r["db_slug"]))
        keeper_slug = choose_duplicate_keeper(rows_c)
        duplicates.append({"upc": upc, "rows": rows_c, "databases": [r["db_label"] for r in rows_c],
                           "keeper_slug": keeper_slug})
    duplicates.sort(key=lambda g: (-len(g["rows"]), g["upc"]))
    for field in missing:
        missing[field].sort(key=lambda r: (r["db_label"].lower(), r["upc"]))
    invalid.sort(key=lambda r: (r["db_label"].lower(), r["upc"]))
    db_labels = []
    for slug in sorted(dbs):
        db_labels.append({"slug": slug, "label": labels.get(slug) or slug})
    return {
        "summary": {
            "products": len(all_rows),
            "databases": len(dbs),
            "duplicate_groups": len(duplicates),
            "duplicate_rows": sum(len(g["rows"]) for g in duplicates),
            "missing": {f: len(missing[f]) for f in MISSING_FIELDS},
            "invalid_gtins": len(invalid),
        },
        "duplicates": duplicates,
        "missing": missing,
        "invalid_gtins": invalid,
        "databases": db_labels,
    }


def _source_value_ok(field: str, value: Any, allowed_categories: Iterable[str] | None) -> bool:
    if is_empty_value(value, field):
        return False
    if field == "category" and allowed_categories:
        allowed = {str(c).strip().lower() for c in allowed_categories if str(c).strip()}
        if allowed and str(value).strip().lower() not in allowed:
            return False
    if field in PRICE_FIELDS:
        try:
            return float(value) >= 0
        except (TypeError, ValueError):
            return False
    return True


def build_cross_aisle_preview(rows: Iterable[dict],
                              target_keys: set[tuple[str, str]] | None = None,
                              fields: Iterable[str] | None = None,
                              source_slug: str | None = None,
                              labels: dict[str, str] | None = None,
                              allowed_categories: Iterable[str] | None = None) -> list[dict]:
    """Preview filling empty fields from the SAME UPC in another aisle DB."""
    labels = dict(labels or {})
    rows_list = list(rows or [])
    selected = [f for f in (fields or ENRICH_FIELDS) if f in ENRICH_FIELDS]
    by_upc: dict[str, list[dict]] = {}
    for r in rows_list:
        by_upc.setdefault(str(r.get("upc") or "").strip(), []).append(r)
    targets = []
    for r in rows_list:
        key = make_row_key(r)
        if target_keys is not None and key not in target_keys:
            continue
        targets.append(r)
    targets.sort(key=lambda r: (_row_db_label(r, labels).lower(), _row_db_slug(r),
                                str(r.get("upc") or "")))
    proposals: list[dict] = []
    for target in targets:
        slug = _row_db_slug(target)
        upc = str(target.get("upc") or "").strip()
        sources = [s for s in by_upc.get(upc, [])
                   if _row_db_slug(s) != slug
                   and (source_slug is None or _row_db_slug(s) == source_slug)]
        if not sources:
            continue
        sources = sorted(sources, key=lambda s: (_row_db_label(s, labels).lower(),
                                                 _row_db_slug(s)))
        proposed: dict[str, Any] = {}
        changes: list[dict] = []
        field_sources: dict[str, str] = {}
        for field in selected:
            if not is_empty_value(target.get(field), field):
                continue
            for src in sources:
                val = src.get(field)
                if not _source_value_ok(field, val, allowed_categories):
                    continue
                if field in PRICE_FIELDS:
                    val = float(val)
                else:
                    val = str(val).strip()
                proposed[field] = val
                changes.append({"field": field, "label": FIELD_LABELS.get(field, field),
                                "after": val})
                field_sources[field] = _row_db_label(src, labels)
                break
        if not proposed:
            continue
        c = compact_row(target, labels)
        proposals.append({
            "db_slug": slug, "db_label": c["db_label"], "upc": upc,
            "title": c["title"], "brand": c["brand"], "rev": c["rev"],
            "fields": proposed, "changes": changes,
            "field_sources": field_sources,
            "source": ", ".join(sorted(set(field_sources.values()))),
            "source_kind": "cross-aisle",
        })
    return proposals


def build_external_preview(rows: Iterable[dict],
                           lookups: dict[str, dict],
                           target_keys: set[tuple[str, str]] | None = None,
                           fields: Iterable[str] | None = None,
                           labels: dict[str, str] | None = None,
                           allowed_categories: Iterable[str] | None = None) -> list[dict]:
    """Preview filling empty fields from external lookup results.

    ``lookups`` maps UPC -> ``{found, source, info, had_error}``.
    """
    labels = dict(labels or {})
    selected = [f for f in (fields or ENRICH_FIELDS) if f in ENRICH_FIELDS]
    targets = []
    for r in rows or []:
        key = make_row_key(r)
        if target_keys is not None and key not in target_keys:
            continue
        targets.append(r)
    targets.sort(key=lambda r: (_row_db_label(r, labels).lower(), _row_db_slug(r),
                                str(r.get("upc") or "")))
    proposals: list[dict] = []
    for target in targets:
        slug = _row_db_slug(target)
        upc = str(target.get("upc") or "").strip()
        result = lookups.get(upc) or {}
        if not result.get("found"):
            continue
        info = result.get("info") or {}
        proposed: dict[str, Any] = {}
        changes: list[dict] = []
        for field in selected:
            if not is_empty_value(target.get(field), field):
                continue
            val = info.get(field)
            if not _source_value_ok(field, val, allowed_categories):
                continue
            if field in PRICE_FIELDS:
                val = float(val)
            else:
                val = str(val).strip()
            proposed[field] = val
            changes.append({"field": field, "label": FIELD_LABELS.get(field, field),
                            "after": val})
        if not proposed:
            continue
        c = compact_row(target, labels)
        proposals.append({
            "db_slug": slug, "db_label": c["db_label"], "upc": upc,
            "title": c["title"], "brand": c["brand"], "rev": c["rev"],
            "fields": proposed, "changes": changes,
            "field_sources": {f: (result.get("source") or "online lookup") for f in proposed},
            "source": result.get("source") or "online lookup",
            "source_kind": "external",
        })
    return proposals


def recheck_proposal(target_row: dict, proposed_fields: dict,
                     allowed_categories: Iterable[str] | None = None) -> dict:
    """Return only fields still empty on the current target row (never overwrite)."""
    out: dict[str, Any] = {}
    for field, val in (proposed_fields or {}).items():
        if field not in ENRICH_FIELDS:
            continue
        if not is_empty_value(target_row.get(field), field):
            continue
        if not _source_value_ok(field, val, allowed_categories):
            continue
        out[field] = float(val) if field in PRICE_FIELDS else str(val).strip()
    return out


def enrich_targets(rows: Iterable[dict], target_keys: set[tuple[str, str]] | None = None,
                   fields: Iterable[str] | None = None) -> list[dict]:
    """Rows that have at least one empty selected enrichment field."""
    selected = [f for f in (fields or ENRICH_FIELDS) if f in ENRICH_FIELDS]
    out = []
    for r in rows or []:
        key = make_row_key(r)
        if target_keys is not None and key not in target_keys:
            continue
        if any(is_empty_value(r.get(f), f) for f in selected):
            out.append(r)
    return out


def describe_proposal(proposal: dict) -> str:
    bits = []
    for ch in proposal.get("changes") or []:
        bits.append(f"{ch.get('label', ch.get('field'))} → {ch.get('after')}")
    return "; ".join(bits)

