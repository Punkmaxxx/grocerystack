"""Data-quality work inbox for the CoPOS Bridge (local/desktop source).

Combines the 10.10-style App <-> CoPOS catalog audit, Barcode Inventory
data-quality findings, Spoilage Tracker lots, Sell-By Risk, expired CoPOS sale
windows and mapping-registry gaps into deterministic, idempotent findings that
the web Work Inbox can push into the shared workflow task inbox.
"""
from __future__ import annotations

import csv
import datetime as dt
import os
from collections import Counter, defaultdict

import normalize as nz
import sell_by as sb
import price_sync as ps
import mapping_registry as mr

UNKNOWN_EXPIRY = "9999-12-31"


def _clean(value, max_len=200):
    return nz.clean_text(value)[:max_len]


def _num(value, default=0.0):
    n = nz.parse_number(value)
    return default if n is None else n


def _day(value):
    text = _clean(value, 40)
    if not text:
        return ""
    parsed = nz.parse_date_iso(text)
    if isinstance(parsed, dt.date):
        return parsed.isoformat()
    if isinstance(parsed, str) and parsed:
        return parsed[:10]
    return text[:10]


def _today(today=None):
    if today:
        day = _day(today)
        if day:
            return day
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


def _priority(severity):
    return {"urgent": "urgent", "high": "high", "low": "low"}.get(severity, "normal")


def _finding(kind, severity, task_type, title, detail, suggestion, db_slug, upc,
             item_code, source_system, source_ref, extra_key=""):
    slug = _clean(db_slug, 120).lower()
    code = _clean(item_code or upc, 80).replace("'", "", 1) if _clean(item_code or upc, 80).startswith("'") else _clean(item_code or upc, 80)
    key_code = code or _clean(extra_key or title, 120)
    return {
        "key": f"dq:v1:{kind}:{slug or '_'}:{key_code}",
        "kind": kind,
        "severity": severity,
        "priority": _priority(severity),
        "task_type": task_type,
        "title": _clean(title, 220),
        "detail": _clean(detail, 1600),
        "suggestion": _clean(suggestion, 300),
        "db_slug": slug,
        "upc": _clean(upc, 80),
        "item_code": _clean(item_code, 80),
        "source_system": source_system,
        "source_ref": _clean(source_ref or kind, 120),
        "dismissible": True,
    }


def _qty(row):
    q = row.get("qty", row.get("quantity_on_hand"))
    return int(round(_num(q, 0)))


def _label(row):
    return _clean(row.get("title") or row.get("description") or row.get("upc"))


def _slug(row):
    return _clean(row.get("source_slug") or row.get("db_slug") or row.get("source_db"), 120)


def build_data_quality_findings(catalog: dict | None, copos_items: list[dict] | None,
                                copos_price_items: list[dict] | None,
                                spoilage_rows: list[dict] | None, databases: list[dict] | None = None,
                                registry=None, today: str | None = None,
                                limit: int = 500) -> dict:
    today_val = _today(today)
    cap = max(1, int(limit or 500))
    rows = (catalog or {}).get("rows") or []
    dbs = databases if databases is not None else ((catalog or {}).get("databases") or [])
    db_labels = {}
    for d in dbs:
        slug = _clean(d.get("slug") or d.get("db_slug") or "", 120)
        db_labels[slug] = _clean(d.get("label") or d.get("db_label") or slug)
    db_name = lambda s: db_labels.get(_clean(s, 120), s)

    copos_items = copos_items or []
    copos_price_items = copos_price_items if copos_price_items is not None else copos_items
    spoilage_rows = spoilage_rows or []
    findings = []

    by_upc = {}
    by_canonical = {}
    groups = defaultdict(list)
    for r in rows:
        upc = _clean(r.get("upc"), 80)
        if not upc:
            continue
        by_upc.setdefault(upc, r)
        ck = r.get("canonical_key") or nz.canonical_code(upc)
        if ck:
            by_canonical.setdefault(ck, r)
            groups[ck].append(r)

    # Catalog audit using price sync + item matcher
    try:
        price_result = ps.score_price_sync(catalog or {}, copos_price_items, today=today_val,
                                           limit=max(cap, 500), mapping=registry)
    except Exception:
        price_result = {"rows": [], "summary": {}, "copos_only": [], "local_only": []}
    for row in price_result.get("rows") or []:
        issues = list(row.get("issues") or [])
        code = _clean(row.get("copos_code") or row.get("upc"), 80)
        upc = _clean(row.get("upc"), 80)
        slug = _clean(row.get("db_slug"), 120)
        desc = _clean(row.get("description") or upc, 90)
        if any(x.startswith("srp_") for x in issues):
            findings.append(_finding(
                "srp_mismatch", "medium", "markdowns", f"Review SRP drift: {desc}",
                "; ".join(issues), "Use Price Sync (draft price batch / IPTMP) or Import overwrite after checking source.",
                slug, upc, code, "CoPOS catalog audit", "10.10-app-copos"))
        if any(x.startswith("cost_") for x in issues):
            findings.append(_finding(
                "cost_mismatch", "medium", "markdowns", f"Review cost drift: {desc}",
                "; ".join(issues), "Use Price Sync (draft price batch / IPTMP) or Import overwrite after checking source.",
                slug, upc, code, "CoPOS catalog audit", "10.10-app-copos"))
        if any("_missing_" in x for x in issues):
            findings.append(_finding(
                "missing_price", "medium", "markdowns", f"Review missing price data: {desc}",
                "; ".join(issues), "Complete SRP/cost in Barcode Inventory or CoPOS item template and re-run Price Sync.",
                slug, upc, code, "CoPOS catalog audit", "10.10-app-copos"))
        if row.get("sale_issue") == "sale_expired":
            findings.append(_finding(
                "expired_sale_window", "high", "markdowns", f"Clear expired CoPOS sale: {desc}",
                f"Sale price {_num(row.get('sale', {}).get('price')):.2f} ended {row.get('sale', {}).get('ends', '')} · CoPOS code {code}",
                "Verify/clear the expired sale window in CoPOS pricing/sale file or amend.",
                slug, upc, code, "CoPOS", "sale-window"))

    by_raw, by_canonical_c = sb._build_copos_matcher(copos_items)
    matched_copos = set()
    for ck, group in groups.items():
        primary = sorted(group, key=lambda r: (
            1 if _clean(r.get("source_slug") or r.get("db_slug")).lower() != "default" else 0,
            1 if _qty(r) > 0 else 0, 1 if _clean(r.get("title")) else 0, _qty(r)))[-1]
        upc = _clean(primary.get("upc"), 80)
        item, method = sb.match_copos_item(upc, by_raw, by_canonical_c, mapping=registry)
        if item is None:
            findings.append(_finding(
                "copos_missing_item", "medium", "custom",
                f"Add to CoPOS export: {_label(primary)}",
                f"Missing from active CoPOS items · aisle {db_name(_slug(primary)) or 'unknown'} · code {upc}",
                "Use Export → CoPOS / generate ITEMS###.TXT, or review the item mapping.",
                _slug(primary), upc, _clean(item.get("code")) if item else upc,
                "CoPOS catalog audit", "10.10-app-copos"))
        else:
            matched_copos.add(_clean(item.get("code"), 80))
            cdesc = _clean(item.get("description"), 120).casefold()
            ldesc = _clean(primary.get("title") or primary.get("description"), 120).casefold()
            if cdesc and ldesc and cdesc != ldesc:
                findings.append(_finding(
                    "description_drift", "low", "custom",
                    f"Review description drift: {_clean(primary.get('title') or upc, 90)}",
                    f"Local description '{_clean(primary.get('title'), 90)}' vs CoPOS '{_clean(item.get('description'), 90)}' · code {upc}",
                    "Confirm canonical description; update CoPOS export or Barcode Inventory.",
                    _slug(primary), upc, _clean(item.get("code")) or upc,
                    "CoPOS catalog audit", "10.10-app-copos"))
    for item in copos_items:
        code = _clean(item.get("code"), 80)
        if not code or code in matched_copos:
            continue
        sales6 = _num(item.get("sales_6mo"), 0)
        findings.append(_finding(
            "copos_mover_unmapped" if sales6 > 0 else "copos_only_item",
            "high" if sales6 > 0 else "low",
            "counts" if sales6 > 0 else "custom",
            (f"Map CoPOS mover into Barcode Inventory: {_clean(item.get('description') or code, 80)}"
             if sales6 > 0 else f"Review CoPOS-only item: {_clean(item.get('description') or code, 90)}"),
            (f"6-mo sales {sales6:g}" if sales6 > 0 else "Active in CoPOS, not found in any inventory aisle") + f" · code {code}",
            ("Import via Bridge Import ← CoPOS / Default staging and assign an aisle."
             if sales6 > 0 else "Confirm whether this item is carried; import or deactivate/skip as appropriate."),
            "", "", code, "CoPOS catalog audit", "10.10-app-copos"))

    # Barcode Inventory data quality
    for row in rows:
        upc = _clean(row.get("upc"), 80)
        if not upc:
            continue
        slug = _slug(row)
        qty = _qty(row)
        shelf = row.get("shelf_stock")
        back = row.get("back_stock")
        shelf_n = None if shelf in (None, "") else int(round(_num(shelf)))
        back_n = None if back in (None, "") else int(round(_num(back)))
        if qty < 0 or (shelf_n is not None and shelf_n < 0) or (back_n is not None and back_n < 0):
            detail = f"Aisle {db_name(slug) or slug} · total {qty}"
            if shelf_n is not None:
                detail += f" · shelf {shelf_n} · back {back_n}"
            detail += f" · UPC {upc}"
            findings.append(_finding(
                "negative_stock", "high", "counts", f"Fix negative stock: {_label(row)}",
                detail, "Run a physical count / Count Reconciliation with reason; check recent movement and spoilage deductions.",
                slug, upc, "", "Barcode Inventory", "inventory-stock"))
        missing = []
        if not _clean(row.get("vendor")):
            missing.append("vendor")
        if row.get("cost") in (None, "") or _clean(row.get("cost")) == "":
            missing.append("cost")
        if not _clean(row.get("category")):
            missing.append("category")
        if not _clean(row.get("title") or row.get("description")):
            missing.append("title")
        if not _clean(row.get("brand")):
            missing.append("brand")
        if not _clean(row.get("size")):
            missing.append("size")
        if row.get("srp") in (None, "") and row.get("price") in (None, ""):
            missing.append("SRP")
        if missing:
            findings.append(_finding(
                "missing_metadata", "medium" if "title" in missing else "low", "custom",
                f"Complete metadata: {_label(row)}",
                f"Aisle {db_name(slug) or slug} · missing {', '.join(missing)} · UPC {upc}",
                "Use Barcode Inventory Data quality enrichment (external lookup or cross-aisle fill) or Populate from CoPOS.",
                slug, upc, "", "Barcode Inventory", "data-quality"))

    # Duplicates across aisles
    for ck, group in groups.items():
        slugs = sorted({_slug(p) for p in group if _slug(p)})
        if len(slugs) < 2:
            continue
        sorted_group = sorted(group, key=lambda r: (
            _clean(r.get("source_slug") or r.get("db_slug")).lower() != "default",
            1 if _qty(r) > 0 else 0, 1 if _clean(r.get("title")) else 0, _qty(r)))
        keeper = sorted_group[-1]
        upc = _clean(keeper.get("upc"), 80)
        findings.append(_finding(
            "duplicate_product", "medium", "counts",
            f"Resolve duplicate product: {_label(keeper)} ({upc})",
            f"Found in aisles: {', '.join(db_name(s) for s in slugs)} · suggested keeper {db_name(_slug(keeper))}. " +
            "Totals: " + ", ".join(f"{db_name(_slug(r))}={_qty(r)}" for r in sorted_group),
            "Review Barcode Inventory duplicates (multi-select delete) and keep correct aisle/keeper.",
            _slug(keeper), upc, "", "Barcode Inventory", "duplicates"))

    # Spoilage parity / expired lots / orphan lots
    lots_by_key = defaultdict(list)
    for lot in spoilage_rows:
        if _clean(lot.get("entry_mode")).lower() == "spoilage":
            continue
        rem = int(round(_num(lot.get("remaining", lot.get("quantity", 0)))))
        if rem <= 0:
            continue
        upc = _clean(lot.get("upc"), 80)
        if not upc:
            continue
        ck = nz.canonical_code(upc) or nz.canonical_code(upc) or upc
        lots_by_key[ck].append(lot)
    for ck, lots in lots_by_key.items():
        rem_total = sum(int(round(_num(x.get("remaining", x.get("quantity", 0))))) for x in lots)
        product = by_canonical.get(ck) or by_upc.get(_clean(lots[0].get("upc"), 80))
        first_upc = _clean(lots[0].get("upc"), 80)
        if product:
            qty = _qty(product)
            if qty != rem_total:
                findings.append(_finding(
                    "spoilage_parity", "high", "counts", f"Stock parity mismatch: {_label(product)}",
                    f"Inventory total {qty} vs Spoilage Tracker active lots {rem_total} ({len(lots)} lot(s))" +
                    f" · aisle {db_name(_slug(product)) or 'unknown'} · UPC {_clean(product.get('upc'), 80)}",
                    "Run Audit inventory / Spoilage check or a reason-gated count reconciliation so both systems match.",
                    _slug(product), _clean(product.get("upc"), 80), "",
                    "Spoilage Tracker / Barcode Inventory", "stock-parity"))
        else:
            findings.append(_finding(
                "spoilage_orphan", "medium", "counts", f"Spoilage lot has no inventory product: {first_upc}",
                f"Active lot remaining {rem_total} with no matching Barcode Inventory row.",
                "Find the product in Barcode Inventory, map/alias the UPC, or clear the orphan lot through spoilage check.",
                "", first_upc, "", "Spoilage Tracker", "orphan-lot"))
        expired = [l for l in lots if _day(l.get("expiration_date")) and _day(l.get("expiration_date")) != UNKNOWN_EXPIRY
                   and _day(l.get("expiration_date")) < today_val]
        if expired:
            expired_qty = sum(int(round(_num(x.get("remaining", x.get("quantity", 0))))) for x in expired)
            earliest = min(_day(l.get("expiration_date")) for l in expired)
            findings.append(_finding(
                "expired_lot", "high", "markdowns",
                f"Expired lot: {_label(product) if product else first_upc} ({expired_qty} unit(s))",
                f"Expired on {earliest} · remaining {expired_qty} · aisle {db_name(_slug(product)) if product else 'unknown'} · UPC {first_upc}",
                "Remove/markdown expired stock and check/throw away the lot in Spoilage Tracker.",
                _slug(product) if product else "", _clean(product.get("upc"), 80) if product else first_upc,
                "", "Spoilage Tracker", "expiry"))

    # Sell-By Risk high non-expired
    try:
        risk = sb.score_sell_by_risk(rows, copos_items, spoilage_rows, today=today_val,
                                     window_days=14, limit=300, mapping=registry)
    except Exception:
        risk = {"rows": []}
    for r in risk.get("rows") or []:
        if r.get("risk") != "high" or r.get("expired") or int(_num(r.get("spoilage_remaining"), 0)) <= 0:
            continue
        findings.append(_finding(
            "sell_by_risk", "medium", "markdowns",
            f"Markdown/rotate before expiry: {_clean(r.get('description') or r.get('upc'), 90)}",
            f"Earliest expiry {r.get('earliest_expiry')} ({r.get('days_left')}d left) · lot remaining {r.get('spoilage_remaining')}" +
            f" · at-risk units {r.get('risk_units')} · sales/day {r.get('daily_rate')} ({r.get('sales_basis')})" +
            f" · aisle {r.get('db') or 'unknown'}",
            "Markdown, rotate, or plan a sale; see Sell-By Risk tab for details.",
            r.get("db"), r.get("upc"), "", "Sell-By Risk", "sell-by-risk"))

    # Sale windows may be expired even when item output lacks prices in older files
    for item in copos_price_items:
        sale_price = _num(item.get("sale_price"), 0)
        ends = _day(item.get("sale_ends"))
        if not (sale_price > 0 and ends and ends < today_val):
            continue
        code = _clean(item.get("code"), 80)
        local = by_upc.get(code) or by_canonical.get(nz.canonical_code(code))
        # avoid duplicate if price_sync already emitted the same key
        findings.append(_finding(
            "expired_sale_window", "high", "markdowns",
            f"Clear expired CoPOS sale: {_clean(item.get('description') or code, 90)}",
            f"Sale price {sale_price:.2f} ended {ends} · CoPOS code {code}" +
            (f" · aisle {db_name(_slug(local))}" if local else ""),
            "Verify/clear the expired sale window in CoPOS pricing/sale file or amend.",
            _slug(local) if local else "", _clean(local.get("upc"), 80) if local else code, code,
            "CoPOS", "sale-window"))

    # Mapping registry gaps
    if registry is not None:
        snap = mr.registry_snapshot(registry)
        active_locs = {k.lower() for k, v in (snap.get("locations") or {}).items() if int(v.get("active", 1)) != 0}
        for d in dbs:
            slug = _clean(d.get("slug") or d.get("db_slug"), 120).lower()
            if slug and slug not in active_locs:
                findings.append(_finding(
                    "missing_location_map", "low", "custom",
                    f'Map aisle "{_clean(d.get("label") or d.get("db_label") or slug)}" to a CoPOS location',
                    f"Aisle db_slug {slug} has no active shared-registry location entry; exported CoPOS item Location is blank.",
                    "Open Registry tab → Aisle/location map and add the CoPOS department/location.",
                    slug, "", "", "Mapping Registry", "location-map", extra_key=slug))
        active_cats = {str(k).lower() for k, v in (snap.get("categories") or {}).items() if int(v.get("active", 1)) != 0}
        seen = set()
        for row in rows:
            cat = _clean(row.get("category"), 120)
            if not cat or cat.lower() in seen or cat.lower() in active_cats:
                continue
            seen.add(cat.lower())
            findings.append(_finding(
                "missing_category_map", "low", "custom",
                f'Map category "{cat}" in shared mapping registry',
                "Products use this category but no active registry category mapping exists yet (auto-generated code fallback is used on export).",
                "Open Export tab mapping or Registry tab; confirm/save the CoPOS category code and flags.",
                "", "", "", "Mapping Registry", "category-map", extra_key=cat))

    findings.sort(key=lambda f: ({"urgent": 0, "high": 1, "medium": 2, "low": 3}.get(f["severity"], 9),
                                 f["kind"] + f["title"]))
    dedup = {}
    for f in findings:
        dedup.setdefault(f["key"], f)
    final = list(dedup.values())[:cap]
    by_kind = Counter(f["kind"] for f in final)
    by_sev = Counter(f["severity"] for f in final)
    by_type = Counter(f["task_type"] for f in final)
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "today": today_val,
        "findings": final,
        "summary": {
            "total": len(final),
            "total_before_limit": len(dedup),
            "truncated": len(dedup) > len(final),
            "by_kind": dict(by_kind),
            "by_severity": dict(by_sev),
            "by_task_type": dict(by_type),
        },
    }


def build_from_sources(catalog: dict, copos_db_path: str, spoilage_path: str | None = None,
                       today: str | None = None, limit: int = 500, mapping=None) -> dict:
    copos_items = sb.load_copos_items(copos_db_path)
    try:
        copos_price_items = ps.load_copos_price_items(copos_db_path)
    except Exception:
        copos_price_items = copos_items
    spoilage_rows = sb.load_spoilage_rows(spoilage_path)
    return build_data_quality_findings(
        catalog, copos_items, copos_price_items, spoilage_rows,
        databases=(catalog or {}).get("databases") or [], registry=mapping,
        today=today, limit=limit)


def data_quality_text(result: dict, max_rows: int = 40) -> str:
    s = result.get("summary") or {}
    sev = s.get("by_severity") or {}
    lines = ["DATA-QUALITY WORK INBOX",
             f"Generated {result.get('generated_at', '')} · {s.get('total', 0)} finding(s)" +
             (f" (truncated from {s.get('total_before_limit')})" if s.get("truncated") else "") +
             f" · severity: urgent {sev.get('urgent', 0)} high {sev.get('high', 0)} medium {sev.get('medium', 0)} low {sev.get('low', 0)}"]
    findings = result.get("findings") or []
    if not findings:
        lines.append("No data-quality issues found.")
        return "\n".join(lines) + "\n"
    for f in findings[:max_rows]:
        lines.append(f"  [{f['severity'].upper():<6}] {f['kind']:<20} {f.get('db_slug') or '—'} "
                     f"{f.get('upc') or f.get('item_code') or ''} — {f['title']}")
        if f.get("detail"):
            lines.append(f"      {f['detail']}")
    if len(findings) > max_rows:
        lines.append(f"  … {len(findings) - max_rows} more")
    return "\n".join(lines) + "\n"


def export_findings_json(result: dict, path: str) -> dict:
    import json
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".json"):
        out = os.path.join(str(out), "data-quality-work-inbox.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
        fh.write("\n")
    return {"file": os.path.abspath(out), "findings": len(result.get("findings") or [])}


def export_findings_csv(result: dict, path: str) -> dict:
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".csv"):
        out = os.path.join(str(out), "data-quality-work-inbox.csv")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    cols = ["key", "severity", "priority", "kind", "task_type", "title", "detail",
            "suggestion", "db_slug", "upc", "item_code", "source_system", "source_ref"]
    with open(out, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for f in result.get("findings") or []:
            writer.writerow(f)
    return {"file": os.path.abspath(out), "findings": len(result.get("findings") or [])}
