"""Read-only Analytics Dashboard engine (desktop/local mirror of ``analytics-v1``).

Mirrors the web Worker ``analytics-v1`` model using Barcode Inventory products,
CoPOS active items, staged daily movement rows and Spoilage Tracker lots.
Analytics is strictly read-only: it never writes inventory, spoilage, CoPOS,
price batches, workflow tasks or ledger data, and adds no schema/migration.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import re
from collections import defaultdict

import jsnum
import mapping_registry as mr
import normalize as nz
import price_sync as ps
import replenishment as rp
import sell_by as sb


def _clean(value, max_len=200):
    return nz.clean_text(value)[:max_len]


def _num(value, default=0.0):
    n = nz.parse_number(value)
    return float(default) if n is None else float(n)


def _num_or_none(value):
    n = nz.parse_number(value)
    return None if n is None else float(n)


def _finite(value):
    return value is not None and isinstance(value, (int, float)) and math.isfinite(value)


def _r2(v):
    return jsnum.r2(v)


def _r1(v):
    return jsnum.r1(v)


def _clamp_int(raw, lo, hi, fallback):
    n = jsnum.trunc_int(_num(raw, fallback), fallback)
    return max(lo, min(hi, n))


def _parse_day(value):
    s = _clean(value, 40)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def _today(value=None):
    if value:
        d = _parse_day(value)
        if d:
            return d
    return dt.datetime.now(dt.timezone.utc).date()


def _canon(code):
    raw = _clean(code, 80).replace("'", "")
    return nz.canonical_code(raw) if raw else ""


def _disp_num(value):
    """Compact deterministic display for counts/percentages in insight text."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "0"
    if not math.isfinite(v):
        return "0"
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.10g}"


def normalize_params(raw=None):
    r = raw if isinstance(raw, dict) else {}
    days_raw = r.get("days")
    if days_raw is None:
        days_raw = r.get("range_days")
    if days_raw is None:
        days_raw = r.get("horizon_days", 30)
    days = _clamp_int(days_raw, 1, 365, 30)
    slugs = r.get("db_slugs") or []
    if isinstance(slugs, str):
        slugs = slugs.split(",")
    if not isinstance(slugs, (list, tuple)):
        slugs = []
    slugs = list(dict.fromkeys(_clean(x, 120).lower() for x in slugs if _clean(x, 120)))[:50]
    return {
        "days": days,
        "category": _clean(r.get("category") or "", 120),
        "vendor": _clean(r.get("vendor") or "", 120),
        "db_slugs": slugs,
        "limit": _clamp_int(r.get("limit", 200), 1, 500, 200),
    }


def params_text(params):
    p = normalize_params(params or {})
    return (f"{p['days']} days · category {p['category'] or 'all'} · "
            f"vendor {p['vendor'] or 'all'} · "
            f"aisles {', '.join(p['db_slugs']) if p['db_slugs'] else 'all'}")


def _slug(product):
    return _clean(product.get("db_slug") or product.get("source_slug")
                  or product.get("source_db"), 120).lower()


def _aisle_name(product, slug):
    return (_clean(product.get("source_db"), 120)
            or _clean(product.get("db_slug"), 120)
            or _clean(slug, 120)
            or "(no aisle)")


def _rank(product):
    qty = _num(product.get("quantity_on_hand", product.get("qty")), 0.0)
    slug_r = _slug(product)
    return (qty > 0, slug_r != "default",
            bool(_clean(product.get("title") or product.get("description"))), qty)


def _empty_metrics():
    return {"units": 0.0, "revenue": 0.0, "cogs": 0.0, "gross": 0.0, "spoiled": 0.0}


def _add_metrics(target, units, revenue, cogs, gross, spoiled):
    target["units"] += units
    target["revenue"] += revenue
    target["cogs"] += cogs
    target["gross"] += gross
    target["spoiled"] += spoiled


def _finish_summary(raw, items_sold, days_with_sales, days):
    units = raw["units"]
    revenue = raw["revenue"]
    gross = raw["gross"]
    spoiled = raw["spoiled"]
    margin = (gross / revenue * 100.0) if revenue > 0 else 0.0
    denom = units + spoiled
    shrink = (spoiled / denom * 100.0) if denom > 0 else 0.0
    return {
        "units_sold": _r2(units),
        "revenue": _r2(revenue),
        "cogs": _r2(raw["cogs"]),
        "gross_profit": _r2(gross),
        "margin_pct": _r1(margin),
        "items_sold": int(items_sold),
        "days_with_sales": int(days_with_sales),
        "avg_daily_units": _r1(units / days),
        "avg_daily_revenue": _r1(revenue / days),
        "qty_spoiled": _r2(spoiled),
        "shrink_rate_pct": _r1(shrink),
    }


def _delta(cur, prev):
    out = {}
    for key in ("units_sold", "revenue", "gross_profit", "margin_pct",
                "qty_spoiled", "shrink_rate_pct"):
        cv = cur.get(key) or 0.0
        pv = prev.get(key) or 0.0
        diff = float(cv) - float(pv)
        out[key] = _r1(diff) if key in ("margin_pct", "shrink_rate_pct") else _r2(diff)
    pct = {}
    for key in ("units_sold", "revenue", "gross_profit", "qty_spoiled"):
        cv = float(cur.get(key) or 0.0)
        pv = float(prev.get(key) or 0.0)
        if abs(pv) <= 0.00001:
            pct[key] = None
        else:
            pct[key] = _r1(((cv - pv) / abs(pv)) * 100.0)
    return out, pct


def _build_product_index(primary, mapping):
    """Map product / CoPOS code candidates to primary product canonical keys."""
    index = {}
    for ck in sorted(primary):
        prod = primary[ck]
        upc = prod["upc"]
        aliases = [ck, upc, _clean(prod.get("raw_upc"), 80)]
        item = prod.get("item")
        if item:
            aliases.extend([_clean(item.get("code"), 80), _clean(item.get("alt_code"), 80)])
        try:
            aliases.extend(sb._candidate_keys(upc, mapping))
        except Exception:
            pass
        for raw in aliases:
            raw = _clean(raw, 80)
            if not raw:
                continue
            index.setdefault(raw, ck)
            canon = _canon(raw)
            if canon:
                index.setdefault(canon, ck)
    return index


def _fetch_movement_entity(code, canonical_key, index, by_raw, by_canon, mapping):
    candidates = []

    def add(v):
        v = _clean(v, 80)
        if v and v not in candidates:
            candidates.append(v)

    row_key = _clean(canonical_key, 80)
    add(row_key)
    if row_key:
        add(_canon(row_key))
    raw = _clean(code, 80).replace("'", "")
    add(raw)
    if raw:
        add(_canon(raw))
    try:
        for cand in sb._candidate_keys(raw, mapping):
            add(cand)
            add(_canon(cand))
    except Exception:
        pass
    item, _method = sb.match_copos_item(raw, by_raw, by_canon, mapping=mapping)
    if item:
        for f in ("code", "alt_code"):
            val = _clean(item.get(f), 80)
            add(val)
            if val:
                add(_canon(val))
    for cand in candidates:
        hit = index.get(cand)
        if hit:
            return hit
    return None


def _lot_index(primary, mapping):
    index = {}
    for ck in sorted(primary):
        upc = primary[ck]["upc"]
        keys = [upc, _canon(upc)]
        try:
            keys.extend(sb._candidate_keys(upc, mapping))
        except Exception:
            pass
        for raw in keys:
            raw = _clean(raw, 80)
            if not raw:
                continue
            index.setdefault(raw, ck)
            canon = _canon(raw)
            if canon:
                index.setdefault(canon, ck)
    return index


def _resolve_lot(upc, index, mapping):
    raw = _clean(upc, 80).replace("'", "")
    candidates = [raw]
    canon = _canon(raw)
    if canon:
        candidates.append(canon)
    try:
        for alias in mr.alias_candidates(raw, mapping):
            candidates.append(_clean(alias, 80))
            candidates.append(_canon(alias))
    except Exception:
        pass
    for cand in candidates:
        hit = index.get(cand)
        if hit:
            return hit
    return None


def build_analytics(products, copos_items, daily_movements, spoilage_rows,
                    registry=None, params=None, today=None, limit=200,
                    include_unmatched=True, health=None):
    p = normalize_params(params or {})
    today_date = _today(today)
    today_iso = today_date.isoformat()
    days = p["days"]
    cur_from = today_date - dt.timedelta(days=days - 1)
    cur_to = today_date
    prev_to = cur_from - dt.timedelta(days=1)
    prev_from = prev_to - dt.timedelta(days=days - 1)
    period = {
        "days": days,
        "from": cur_from.isoformat(),
        "to": cur_to.isoformat(),
        "previous_from": prev_from.isoformat(),
        "previous_to": prev_to.isoformat(),
    }
    cat_filter = p["category"].lower()
    vendor_filter = p["vendor"].lower()
    aisle_filter = set(p["db_slugs"])
    filters_active = bool(cat_filter or vendor_filter or aisle_filter)
    if limit is None:
        cap_src = p["limit"]
    elif limit == 200 and isinstance(params, dict) and params.get("limit") is not None:
        cap_src = p["limit"]
    else:
        cap_src = limit
    cap = _clamp_int(cap_src, 1, 500, p["limit"])

    active_items = [it for it in (copos_items or [])
                    if _clean(it.get("active"), 10).upper() != "N"]
    by_raw, by_canon = sb._build_copos_matcher(active_items)

    # --- inventory snapshot: primary product per canonical UPC key ---------
    primary = {}
    for product in products or []:
        category = _clean(product.get("category"), 120)
        if cat_filter and category.lower() != cat_filter:
            continue
        vendor = _clean(product.get("vendor"), 120)
        if vendor_filter and vendor.lower() != vendor_filter:
            continue
        slug = _slug(product)
        if aisle_filter and slug not in aisle_filter:
            continue
        upc = _clean(product.get("upc"), 80)
        if not upc:
            continue
        key = _canon(upc)
        if not key:
            continue
        prev = primary.get(key)
        if prev is None or _rank(product) > _rank(prev):
            primary[key] = product

    products_by_key = {}
    for key, product in primary.items():
        upc = _clean(product.get("upc"), 80)
        slug = _slug(product)
        item, _method = sb.match_copos_item(upc, by_raw, by_canon, mapping=registry)
        qty_raw = product.get("quantity_on_hand")
        if qty_raw is None:
            qty_raw = product.get("qty")
        qty = jsnum.trunc_int(_num(qty_raw, 0.0), 0)
        shelf = jsnum.trunc_int(_num(product.get("shelf_stock"), 0.0), 0)
        back = jsnum.trunc_int(_num(product.get("back_stock"), 0.0), 0)
        if product.get("srp") is not None:
            srp_raw = product.get("srp")
        elif product.get("price") is not None:
            srp_raw = product.get("price")
        elif item is not None:
            srp_raw = item.get("unit_srp")
        else:
            srp_raw = None
        if product.get("cost") is not None:
            cost_raw = product.get("cost")
        elif item is not None:
            cost_raw = item.get("unit_cost")
        else:
            cost_raw = None
        srp = _num_or_none(srp_raw)
        cost = _num_or_none(cost_raw)
        category = _clean(product.get("category"), 120) or "Uncategorized"
        vendor = _clean(product.get("vendor"), 120) or "(no vendor)"
        desc = _clean(product.get("title") or product.get("description")
                      or (item or {}).get("description") or upc, 160)
        stock_cost_raw = max(0, qty) * (cost if cost is not None else 0.0)
        stock_srp_raw = max(0, qty) * (srp if srp is not None else 0.0)
        products_by_key[key] = {
            "key": key,
            "upc": upc,
            "description": desc,
            "category": category,
            "db_slug": slug,
            "aisle_name": _aisle_name(product, slug),
            "vendor": vendor,
            "qty": qty,
            "shelf": shelf,
            "back": back,
            "srp": srp,
            "cost": cost,
            "stock_value_cost": stock_cost_raw,
            "stock_value_srp": stock_srp_raw,
            "out_of_stock": qty <= 0,
            "negative": qty < 0,
            "item": item,
            "unmatched": False,
            "has_current": True,
            "cur": _empty_metrics(),
            "prev": _empty_metrics(),
            "cur_spoil_value": 0.0,
        }

    entity_index = _build_product_index(products_by_key, registry)

    # --- daily movement rows (current + previous periods) -------------------
    cur_raw = _empty_metrics()
    prev_raw = _empty_metrics()
    cur_items = set()
    prev_items = set()
    daily_raw = {}
    daily_items = defaultdict(set)
    prev_date_units = defaultdict(float)
    current_rows = 0
    entity_list = list(products_by_key.values())

    for raw_row in daily_movements or []:
        row = dict(raw_row) if not isinstance(raw_row, dict) else raw_row
        row_day = _parse_day(row.get("period_end"))
        if row_day is None:
            continue
        in_current = cur_from <= row_day <= cur_to
        in_previous = prev_from <= row_day <= prev_to
        if not in_current and not in_previous:
            continue

        code = _clean(row.get("item_code") or row.get("code"), 80)
        row_canon = _clean(row.get("canonical_key"), 80)
        ck = _fetch_movement_entity(code, row_canon, entity_index, by_raw, by_canon, registry)
        entity = products_by_key.get(ck) if ck else None
        if entity is None:
            if not (include_unmatched and not filters_active):
                continue
            upc = row_canon or _canon(code) or code
            if not upc:
                continue
            key = "UNMAPPED:" + (code or upc)
            entity = next((e for e in entity_list if e and e.get("key") == key), None)
            if entity is None:
                entity = {
                    "key": key,
                    "upc": upc,
                    "description": _clean(row.get("description") or upc, 160),
                    "category": "Unmapped",
                    "db_slug": "",
                    "aisle_name": "(no aisle)",
                    "vendor": "(no vendor)",
                    "qty": 0,
                    "shelf": 0,
                    "back": 0,
                    "srp": None,
                    "cost": None,
                    "stock_value_cost": 0.0,
                    "stock_value_srp": 0.0,
                    "out_of_stock": True,
                    "negative": False,
                    "item": None,
                    "unmatched": True,
                    "has_current": False,
                    "cur": _empty_metrics(),
                    "prev": _empty_metrics(),
                    "cur_spoil_value": 0.0,
                    "_item_code": code or upc,
                }
                entity_list.append(entity)

        qty_sold = _num(row.get("qty_sold"), 0.0)
        qty_spoiled = _num(row.get("qty_spoiled"), 0.0)
        current_unit_srp = _num_or_none(row.get("current_unit_srp"))
        current_unit_cost = _num_or_none(row.get("current_unit_cost"))
        total_srp = _num_or_none(row.get("total_srp"))
        total_cogs = _num_or_none(row.get("total_cogs"))
        gross_profit = _num_or_none(row.get("gross_profit"))
        if entity.get("unmatched"):
            if entity.get("srp") is None and current_unit_srp is not None:
                entity["srp"] = current_unit_srp
            if entity.get("cost") is None and current_unit_cost is not None:
                entity["cost"] = current_unit_cost
        product_srp = entity.get("srp") if not entity.get("unmatched") else None
        product_cost = entity.get("cost") if not entity.get("unmatched") else None
        if _finite(total_srp):
            revenue = total_srp
        else:
            revenue = qty_sold * (current_unit_srp or product_srp or 0.0)
        if _finite(total_cogs):
            cogs = total_cogs
        else:
            cogs = qty_sold * (current_unit_cost or product_cost or 0.0)
        gross = gross_profit if _finite(gross_profit) else revenue - cogs
        if entity.get("unmatched"):
            spoil_unit = (current_unit_cost if current_unit_cost is not None
                          else (current_unit_srp if current_unit_srp is not None else 0.0))
        else:
            cost_cand = (current_unit_cost if current_unit_cost is not None
                         else entity.get("cost"))
            srp_cand = (current_unit_srp if current_unit_srp is not None
                        else entity.get("srp"))
            spoil_unit = cost_cand if cost_cand is not None else (
                srp_cand if srp_cand is not None else 0.0)

        if in_current:
            entity["has_current"] = True
            current_rows += 1
            _add_metrics(entity["cur"], qty_sold, revenue, cogs, gross, qty_spoiled)
            entity["cur_spoil_value"] += qty_spoiled * spoil_unit
            _add_metrics(cur_raw, qty_sold, revenue, cogs, gross, qty_spoiled)
            day_key = row_day.isoformat()
            if day_key not in daily_raw:
                daily_raw[day_key] = _empty_metrics()
            _add_metrics(daily_raw[day_key], qty_sold, revenue, cogs, gross, qty_spoiled)
            if qty_sold > 0:
                cur_items.add(entity["key"])
                daily_items[day_key].add(entity["key"])
        if in_previous:
            _add_metrics(entity["prev"], qty_sold, revenue, cogs, gross, qty_spoiled)
            _add_metrics(prev_raw, qty_sold, revenue, cogs, gross, qty_spoiled)
            prev_date_units[row_day.isoformat()] += qty_sold
            if qty_sold > 0:
                prev_items.add(entity["key"])

    cur_days_with_sales = sum(1 for m in daily_raw.values() if m["units"] > 0)
    prev_days_with_sales = sum(1 for v in prev_date_units.values() if v > 0)
    current_summary = _finish_summary(cur_raw, len(cur_items), cur_days_with_sales, days)
    previous_summary = _finish_summary(prev_raw, len(prev_items), prev_days_with_sales, days)
    delta, delta_pct = _delta(current_summary, previous_summary)

    # --- spoilage lots (Spoilage Tracker active lots) -----------------------
    lots_raw = []
    lot_idx = _lot_index(products_by_key, registry)
    for raw_lot in spoilage_rows or []:
        lot = dict(raw_lot) if not isinstance(raw_lot, dict) else raw_lot
        if _clean(lot.get("entry_mode"), 20).lower() == "spoilage":
            continue
        if int(_num(lot.get("deleted"), 0)) != 0:
            continue
        if lot.get("quantity") is not None:
            rem = max(0, jsnum.trunc_int(_num(lot.get("quantity")) - _num(lot.get("thrown_away"))))
        else:
            rem = max(0, jsnum.trunc_int(_num(lot.get("remaining"))))
        if rem <= 0:
            continue
        upc = _clean(lot.get("upc"), 80)
        if not upc:
            continue
        expiry = _parse_day(lot.get("expiration_date"))
        days_left = (expiry - today_date).days if expiry else None
        location = "shelf" if _clean(lot.get("location")).lower() in ("shelf", "shelves") else "backstock"
        ck = _resolve_lot(upc, lot_idx, registry)
        product = products_by_key.get(ck) if ck else None
        if product is not None:
            description = product["description"]
            category = product["category"]
            db_slug = product["db_slug"]
            cost = product["cost"]
            srp = product["srp"]
        else:
            if filters_active:
                continue
            description = _clean(lot.get("description") or upc, 160)
            category = "Unmapped"
            db_slug = ""
            cost = None
            srp = None
        est_raw = rem * (cost if cost is not None else (srp if srp is not None else 0.0))
        lots_raw.append({
            "upc": upc,
            "description": description,
            "category": category,
            "db_slug": db_slug,
            "expiration_date": expiry.isoformat() if expiry else "",
            "days_left": days_left,
            "remaining": rem,
            "location": location,
            "estimated_value_raw": est_raw,
            "matched": product is not None,
        })

    expiring_7_units_raw = 0
    expiring_14_units_raw = 0
    expired_units_raw = 0
    expiring_7_value_raw = 0.0
    at_risk_value_raw = 0.0
    expired_value_raw = 0.0
    matched_expiring_7_units_raw = 0
    matched_expiring_14_units_raw = 0
    matched_expired_units_raw = 0
    matched_expiring_7_value_raw = 0.0
    matched_at_risk_value_raw = 0.0
    matched_expired_value_raw = 0.0
    matched_expired_lots = 0
    expiring_rows_all = []
    for lot in lots_raw:
        dl = lot["days_left"]
        if dl is not None:
            matched = bool(lot.get("matched"))
            if dl < 0:
                expired_units_raw += lot["remaining"]
                expired_value_raw += lot["estimated_value_raw"]
                if matched:
                    matched_expired_units_raw += lot["remaining"]
                    matched_expired_value_raw += lot["estimated_value_raw"]
                    matched_expired_lots += 1
            if 0 <= dl <= 7:
                expiring_7_units_raw += lot["remaining"]
                expiring_7_value_raw += lot["estimated_value_raw"]
                if matched:
                    matched_expiring_7_units_raw += lot["remaining"]
                    matched_expiring_7_value_raw += lot["estimated_value_raw"]
            if 0 <= dl <= 14:
                expiring_14_units_raw += lot["remaining"]
                if matched:
                    matched_expiring_14_units_raw += lot["remaining"]
            if dl <= 14:
                at_risk_value_raw += lot["estimated_value_raw"]
                if matched:
                    matched_at_risk_value_raw += lot["estimated_value_raw"]
                expiring_rows_all.append(lot)

    expiring_rows_all.sort(key=lambda l: (l["expiration_date"], -l["remaining"], l["upc"]))
    expiring_rows = [{
        "upc": l["upc"],
        "description": l["description"],
        "category": l["category"],
        "db_slug": l["db_slug"],
        "expiration_date": l["expiration_date"],
        "days_left": l["days_left"],
        "remaining": l["remaining"],
        "location": l["location"],
        "estimated_value": _r2(l["estimated_value_raw"]),
    } for l in expiring_rows_all[:100]]

    expiring_units_7d = _r2(expiring_7_units_raw)
    expiring_units_14d = _r2(expiring_14_units_raw)
    expired_units = _r2(expired_units_raw)
    spoilage_at_risk_value = _r2(at_risk_value_raw)
    inv_expiring_units_7d = _r2(matched_expiring_7_units_raw)
    inv_expiring_units_14d = _r2(matched_expiring_14_units_raw)
    inv_expired_units = _r2(matched_expired_units_raw)
    inv_spoilage_at_risk_value = _r2(matched_at_risk_value_raw)

    # --- inventory summary --------------------------------------------------
    prod_values = list(products_by_key.values())
    inventory_summary = {
        "items_in_scope": len(prod_values),
        "on_hand_units": _r2(sum(v["qty"] for v in prod_values)),
        "shelf_units": _r2(sum(v["shelf"] for v in prod_values)),
        "back_units": _r2(sum(v["back"] for v in prod_values)),
        "stock_value_cost": _r2(sum(v["stock_value_cost"] for v in prod_values)),
        "stock_value_srp": _r2(sum(v["stock_value_srp"] for v in prod_values)),
        "out_of_stock_items": sum(1 for v in prod_values if v["out_of_stock"]),
        "negative_stock_items": sum(1 for v in prod_values if v["negative"]),
        "categories": len({v["category"] or "Uncategorized" for v in prod_values}),
        "vendors": len({v["vendor"] or "(no vendor)" for v in prod_values}),
        "aisles": len({v["db_slug"] or "(no aisle)" for v in prod_values}),
        "expiring_units_7d": inv_expiring_units_7d,
        "expiring_units_14d": inv_expiring_units_14d,
        "expired_units": inv_expired_units,
        "spoilage_at_risk_value": inv_spoilage_at_risk_value,
    }

    # --- daily trend (current period) --------------------------------------
    daily = []
    for offset in range(days):
        day = cur_from + dt.timedelta(days=offset)
        date_iso = day.isoformat()
        m = daily_raw.get(date_iso) or _empty_metrics()
        daily.append({
            "date": date_iso,
            "units_sold": _r2(m["units"]),
            "revenue": _r2(m["revenue"]),
            "cogs": _r2(m["cogs"]),
            "gross_profit": _r2(m["gross"]),
            "qty_spoiled": _r2(m["spoiled"]),
            "items_sold": len(daily_items.get(date_iso, ())),
        })

    # --- breakdown entities -------------------------------------------------
    breakdown_entities = [e for e in entity_list
                          if (not e.get("unmatched")) or e.get("has_current")]

    def group_rows(entities, key_fn, name_fn, slug_fn=None):
        groups = {}
        for entity in sorted(entities, key=lambda e: e["key"]):
            gkey = key_fn(entity)
            if gkey not in groups:
                group = {
                    "name": name_fn(entity),
                    "items": 0,
                    "raw": _empty_metrics(),
                    "on_hand_units": 0.0,
                    "stock_value_cost": 0.0,
                }
                if slug_fn is not None:
                    group["slug"] = slug_fn(entity)
                groups[gkey] = group
            g = groups[gkey]
            g["items"] += 1
            cm = entity["cur"]
            _add_metrics(g["raw"], cm["units"], cm["revenue"], cm["cogs"],
                         cm["gross"], cm["spoiled"])
            g["on_hand_units"] += entity["qty"]
            g["stock_value_cost"] += max(0, entity["qty"]) * (
                entity["cost"] if entity.get("cost") is not None else 0.0)
        out = []
        for g in groups.values():
            raw = g["raw"]
            revenue = raw["revenue"]
            margin = (raw["gross"] / revenue * 100.0) if revenue > 0 else 0.0
            row = {
                "name": g["name"],
                "items": g["items"],
                "units_sold": _r2(raw["units"]),
                "revenue": _r2(revenue),
                "cogs": _r2(raw["cogs"]),
                "gross_profit": _r2(raw["gross"]),
                "margin_pct": _r1(margin),
                "qty_spoiled": _r2(raw["spoiled"]),
                "on_hand_units": _r2(g["on_hand_units"]),
                "stock_value_cost": _r2(g["stock_value_cost"]),
            }
            if "slug" in g:
                row["slug"] = g["slug"]
            out.append(row)
        return out

    by_category = group_rows(
        breakdown_entities,
        lambda e: e["category"] or "Uncategorized",
        lambda e: e["category"] or "Uncategorized")
    by_category.sort(key=lambda r: (-r["revenue"], -r["units_sold"],
                                    r["name"].lower()))

    by_aisle = group_rows(
        breakdown_entities,
        lambda e: e["db_slug"] or "",
        lambda e: e["aisle_name"] or "(no aisle)",
        lambda e: e["db_slug"] or "")
    by_aisle.sort(key=lambda r: (-r["revenue"], -r["units_sold"],
                                 r["name"].lower(), r["slug"]))

    by_vendor_full = group_rows(
        breakdown_entities,
        lambda e: e["vendor"] or "(no vendor)",
        lambda e: e["vendor"] or "(no vendor)")
    by_vendor_full.sort(key=lambda r: (-r["revenue"], -r["units_sold"],
                                       r["name"].lower()))
    by_vendor = by_vendor_full[:50]

    # --- top sellers --------------------------------------------------------
    top_rows = []
    for e in breakdown_entities:
        cm = e["cur"]
        revenue = cm["revenue"]
        margin = (cm["gross"] / revenue * 100.0) if revenue > 0 else 0.0
        top_rows.append({
            "upc": e["upc"],
            "description": e["description"],
            "category": e["category"] or "Uncategorized",
            "db_slug": e["db_slug"] or "",
            "vendor": e["vendor"] or "(no vendor)",
            "units_sold": _r2(cm["units"]),
            "revenue": _r2(revenue),
            "cogs": _r2(cm["cogs"]),
            "gross_profit": _r2(cm["gross"]),
            "margin_pct": _r1(margin),
            "qty_spoiled": _r2(cm["spoiled"]),
            "on_hand": int(e["qty"]),
            "srp": None if e.get("srp") is None else _r2(e["srp"]),
            "cost": None if e.get("cost") is None else _r2(e["cost"]),
        })
    top_rows.sort(key=lambda r: (-r["revenue"], -r["units_sold"],
                                 r["description"].lower(), r["upc"]))
    top_sellers = top_rows[:cap]
    rows_total = len(top_rows)
    rows_returned = len(top_sellers)

    # --- spoilage panel -----------------------------------------------------
    spoilage_top = []
    for e in breakdown_entities:
        cm = e["cur"]
        if cm["spoiled"] <= 0:
            continue
        spoilage_top.append({
            "upc": e["upc"],
            "description": e["description"],
            "category": e["category"] or "Uncategorized",
            "db_slug": e["db_slug"] or "",
            "qty_spoiled": _r2(cm["spoiled"]),
            "estimated_value": _r2(e.get("cur_spoil_value", 0.0)),
        })
    spoilage_top.sort(key=lambda r: (-r["qty_spoiled"], -r["estimated_value"],
                                     r["description"].lower(), r["upc"]))
    spoilage = {
        "top_items": spoilage_top,
        "expiring": expiring_rows,
        "expired_units": expired_units,
        "expiring_units_7d": expiring_units_7d,
        "expiring_units_14d": expiring_units_14d,
        "spoilage_at_risk_value": spoilage_at_risk_value,
    }

    # --- deterministic insights --------------------------------------------
    insights = []
    if current_rows == 0:
        insights.append({
            "code": "no_sales",
            "severity": "info",
            "title": "No sales movement rows",
            "detail": f"No staged daily movement data was found for {period['from']}..{period['to']}.",
        })
    if inventory_summary["negative_stock_items"] > 0:
        insights.append({
            "code": "negative_stock",
            "severity": "high",
            "title": "Negative stock needs correction",
            "detail": f"{inventory_summary['negative_stock_items']} item(s) have negative on-hand stock; fix counts before ordering.",
        })
    if matched_expired_units_raw > 0:
        insights.append({
            "code": "expired_stock",
            "severity": "high",
            "title": "Expired lots on hand",
            "detail": (f"{_disp_num(matched_expired_units_raw)} unit(s) across {matched_expired_lots} expired lot(s) "
                       f"are on hand (estimated value ${_r2(matched_expired_value_raw):.2f})."),
        })
    if matched_expiring_7_units_raw > 0:
        insights.append({
            "code": "expiring_soon",
            "severity": "medium",
            "title": "Lots expiring within 7 days",
            "detail": (f"{_disp_num(matched_expiring_7_units_raw)} unit(s) expire within 7 days "
                       f"(estimated value ${_r2(matched_expiring_7_value_raw):.2f})."),
        })
    if inventory_summary["out_of_stock_items"] > 0:
        insights.append({
            "code": "out_of_stock",
            "severity": "medium",
            "title": "Out-of-stock items",
            "detail": f"{inventory_summary['out_of_stock_items']} item(s) have zero or less on-hand stock.",
        })
    shrink_pct = current_summary["shrink_rate_pct"]
    if shrink_pct >= 5:
        insights.append({
            "code": "high_shrink",
            "severity": "high" if shrink_pct >= 10 else "medium",
            "title": "Shrink rate needs attention",
            "detail": f"Spoilage/shrink is {_disp_num(shrink_pct)}% of movement units this period.",
        })
    rev_change = delta_pct.get("revenue")
    if previous_summary["revenue"] > 0 and rev_change is not None:
        if rev_change <= -10.0:
            insights.append({
                "code": "sales_drop",
                "severity": "medium",
                "title": "Sales revenue down",
                "detail": f"Revenue is {_disp_num(abs(rev_change))}% below the previous {days}-day period.",
            })
        elif rev_change >= 10.0:
            insights.append({
                "code": "sales_growth",
                "severity": "info",
                "title": "Sales revenue up",
                "detail": f"Revenue is {_disp_num(rev_change)}% above the previous {days}-day period.",
            })
    health_val = health if isinstance(health, dict) and health else None
    if health_val:
        ps_h = health_val.get("price_sync") or {}
        drift_rows = int(_num(ps_h.get("drift_rows"), 0))
        if drift_rows > 0:
            insights.append({
                "code": "price_drift",
                "severity": "medium",
                "title": "Price drift detected",
                "detail": f"{drift_rows} item price(s) differ between inventory and CoPOS.",
            })
        rp_h = health_val.get("replenishment") or {}
        order_lines = int(_num(rp_h.get("order_lines"), 0))
        if order_lines > 0:
            order_units = _disp_num(_num(rp_h.get("order_units"), 0))
            est_cost = _r2(_num(rp_h.get("estimated_order_cost"), 0))
            insights.append({
                "code": "replenishment",
                "severity": "info",
                "title": "Replenishment suggestions ready",
                "detail": f"{order_lines} order line(s), {order_units} unit(s), est cost ${est_cost:.2f}.",
            })

    assumptions = (
        "Read-only analytics (analytics-v1). Uses staged CoPOS daily movement rows for sales/spoilage "
        "and the Barcode Inventory product snapshot for on-hand stock and spoilage lots. "
        "No writes are made and there are no forecasts."
    )
    return {
        "model_version": "analytics-v1",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "today": today_iso,
        "params": p,
        "params_text": params_text(p),
        "assumptions": assumptions,
        "period": period,
        "summary": {
            "current": current_summary,
            "previous": previous_summary,
            "delta": delta,
            "delta_pct": delta_pct,
            "inventory": inventory_summary,
            "health": health_val,
        },
        "daily": daily,
        "by_category": by_category,
        "by_aisle": by_aisle,
        "by_vendor": by_vendor,
        "top_sellers": top_sellers,
        "rows_total": rows_total,
        "rows_returned": rows_returned,
        "spoilage": spoilage,
        "insights": insights,
    }


def _recent_sales_from_daily_rows(daily_movements, today_date):
    cutoff = today_date - dt.timedelta(days=30)
    out = {}
    for raw_row in daily_movements or []:
        row = dict(raw_row) if not isinstance(raw_row, dict) else raw_row
        day = _parse_day(row.get("period_end"))
        if day is None or day < cutoff or day > today_date:
            continue
        code = _clean(row.get("item_code") or row.get("code"), 80)
        key = _clean(row.get("canonical_key"), 80) or _canon(code)
        if not key:
            continue
        out[key] = out.get(key, 0.0) + _num(row.get("qty_sold"), 0.0)
    return out


def _compute_health(catalog, copos_items, spoilage_rows, daily_movements,
                    store, mapping, today_date, params):
    today_iso = today_date.isoformat()
    health = {}
    # Price drift
    try:
        price_result = ps.score_price_sync(catalog or {}, copos_items or [],
                                           today=today_iso, mapping=mapping)
        ps_summary = dict(price_result.get("summary") or {})
        health["price_sync"] = {
            "drift_rows": int(_num(ps_summary.get("mismatch_rows"), 0)),
            "clean": int(_num(ps_summary.get("clean"), 0)),
            "matched": int(_num(ps_summary.get("matched"), 0)),
            "local_only": int(_num(ps_summary.get("local_only"), 0)),
            "copos_only": int(_num(ps_summary.get("copos_only"), 0)),
        }
    except Exception:
        pass
    # Replenishment
    try:
        recent_sales = None
        if store is not None:
            recent_sales = sb.recent_sales_from_store(store, today_iso)
        if recent_sales is None:
            recent_sales = _recent_sales_from_daily_rows(daily_movements, today_date)
        rp_result = rp.build_replenishment_suggestions(
            (catalog or {}).get("rows") or [], copos_items or [], spoilage_rows or [],
            recent_sales=recent_sales or {}, registry=mapping,
            params={"lead_days": 3, "safety_days": 3, "par_days": 10},
            today=today_iso, limit=500)
        rp_summary = rp_result.get("summary") or {}
        health["replenishment"] = {
            "order_lines": int(_num(rp_summary.get("order_lines"), 0)),
            "order_units": _r2(_num(rp_summary.get("order_units"), 0)),
            "estimated_order_cost": _r2(_num(rp_summary.get("estimated_order_cost"), 0)),
            "by_status": dict(rp_summary.get("by_status") or {}),
            "vendors_with_orders": int(_num(rp_summary.get("vendors_with_orders"), 0)),
        }
    except Exception:
        pass
    return health or None


def build_from_sources(catalog, copos_db_path, spoilage_path=None, store=None,
                       params=None, today=None, limit=200, mapping=None, health=True):
    copos_items = []
    if copos_db_path:
        try:
            copos_items = sb.load_copos_items(copos_db_path)
        except Exception:
            copos_items = []
    spoilage_rows = sb.load_spoilage_rows(spoilage_path)
    daily_movements = []
    if store is not None:
        try:
            daily_movements = [dict(r) for r in store.daily_movement_rows()]
        except Exception:
            daily_movements = []
    today_date = _today(today)
    today_iso = today_date.isoformat()
    health_val = None
    if isinstance(health, dict):
        health_val = health or None
    elif health:
        health_val = _compute_health(catalog, copos_items, spoilage_rows,
                                     daily_movements, store, mapping,
                                     today_date, params or {})
    return build_analytics(
        (catalog or {}).get("rows") or [], copos_items, daily_movements, spoilage_rows,
        registry=mapping, params=params, today=today_iso, limit=limit,
        include_unmatched=True, health=health_val)


def analytics_text(result, max_rows=30):
    res = result or {}
    period = res.get("period") or {}
    summary = res.get("summary") or {}
    cur = summary.get("current") or {}
    prev = summary.get("previous") or {}
    delta = summary.get("delta") or {}
    delta_pct = summary.get("delta_pct") or {}
    inv = summary.get("inventory") or {}
    money = lambda v: f"${float(v or 0):,.2f}"
    pct_txt = lambda v: "—" if v is None else f"{float(v):+.1f}%"
    lines = [
        "ANALYTICS DASHBOARD (analytics-v1 — read-only)",
        f"As of {res.get('today', '')} · {period.get('from', '')}..{period.get('to', '')} "
        f"({period.get('days', 0)} days) · previous {period.get('previous_from', '')}..{period.get('previous_to', '')}",
        f"Scope: {res.get('params_text', '')}",
        f"Current: units {cur.get('units_sold', 0)} · revenue {money(cur.get('revenue'))} · "
        f"COGS {money(cur.get('cogs'))} · gross {money(cur.get('gross_profit'))} "
        f"({cur.get('margin_pct', 0)}%) · qty spoiled {cur.get('qty_spoiled', 0)} "
        f"({cur.get('shrink_rate_pct', 0)}% shrink) · items {cur.get('items_sold', 0)} · "
        f"days with sales {cur.get('days_with_sales', 0)} · avg daily "
        f"{cur.get('avg_daily_units', 0)} u / {money(cur.get('avg_daily_revenue'))}",
        f"Previous: units {prev.get('units_sold', 0)} · revenue {money(prev.get('revenue'))} · "
        f"COGS {money(prev.get('cogs'))} · gross {money(prev.get('gross_profit'))} "
        f"({prev.get('margin_pct', 0)}%) · qty spoiled {prev.get('qty_spoiled', 0)} "
        f"({prev.get('shrink_rate_pct', 0)}% shrink)",
        f"Delta: units {float(delta.get('units_sold', 0)):+g} ({pct_txt(delta_pct.get('units_sold'))}) · "
        f"revenue {float(delta.get('revenue', 0)):+g} ({pct_txt(delta_pct.get('revenue'))}) · "
        f"gross {float(delta.get('gross_profit', 0)):+g} ({pct_txt(delta_pct.get('gross_profit'))}) · "
        f"margin {float(delta.get('margin_pct', 0)):+g}ppt · "
        f"spoiled {float(delta.get('qty_spoiled', 0)):+g} ({pct_txt(delta_pct.get('qty_spoiled'))}) · "
        f"shrink {float(delta.get('shrink_rate_pct', 0)):+g}ppt",
        f"Inventory: items {inv.get('items_in_scope', 0)} · on-hand {inv.get('on_hand_units', 0)} "
        f"(shelf {inv.get('shelf_units', 0)} / back {inv.get('back_units', 0)}) · "
        f"stock cost {money(inv.get('stock_value_cost'))} / SRP {money(inv.get('stock_value_srp'))} · "
        f"out-of-stock {inv.get('out_of_stock_items', 0)} · negative {inv.get('negative_stock_items', 0)} · "
        f"categories {inv.get('categories', 0)} / vendors {inv.get('vendors', 0)} / aisles {inv.get('aisles', 0)} · "
        f"expiring 7d {inv.get('expiring_units_7d', 0)} / 14d {inv.get('expiring_units_14d', 0)} · "
        f"expired {inv.get('expired_units', 0)} · at-risk {money(inv.get('spoilage_at_risk_value'))}",
    ]
    cats = res.get("by_category") or []
    if cats:
        lines.append("Top categories:")
        for row in cats[:min(8, max_rows if max_rows > 0 else 8)]:
            lines.append(
                f"  {row.get('name', ''):<24} items {row.get('items', 0):>4} · "
                f"units {row.get('units_sold', 0)} · revenue {money(row.get('revenue'))} · "
                f"gross {money(row.get('gross_profit'))} ({row.get('margin_pct', 0)}%) · "
                f"on-hand {row.get('on_hand_units', 0)} · stock {money(row.get('stock_value_cost'))}")
    top = res.get("top_sellers") or []
    if top:
        lines.append(f"Top sellers ({min(len(top), max_rows)} of {len(top)}):")
        for row in top[:max_rows]:
            lines.append(
                f"  {row.get('upc', ''):<16} {str(row.get('description', ''))[:40]:<40} "
                f"{str(row.get('db_slug') or '—'):<12} units {row.get('units_sold', 0)} · "
                f"revenue {money(row.get('revenue'))} · gross {money(row.get('gross_profit'))} "
                f"({row.get('margin_pct', 0)}%) · on-hand {row.get('on_hand', 0)} · "
                f"spoiled {row.get('qty_spoiled', 0)}")
    else:
        lines.append("Top sellers: none.")
    spoil = res.get("spoilage") or {}
    top_spoil = spoil.get("top_items") or []
    expiring = spoil.get("expiring") or []
    lines.append("Spoilage:")
    if top_spoil:
        for row in top_spoil[:max_rows]:
            lines.append(
                f"  spoiled {row.get('qty_spoiled', 0)} u · {str(row.get('description', ''))[:40]} "
                f"· est {money(row.get('estimated_value'))} ({row.get('upc', '')})")
    else:
        lines.append("  Top spoiled items: none.")
    if expiring:
        lines.append(f"  Expiring/expired lots ({len(expiring)}):")
        for row in expiring[:min(len(expiring), max_rows)]:
            lines.append(
                f"    {row.get('expiration_date', '')} ({row.get('days_left', 0)}d) · "
                f"{row.get('remaining', 0)} u · {str(row.get('description', ''))[:34]} · "
                f"{row.get('location', '')} · est {money(row.get('estimated_value'))}")
    else:
        lines.append("  Expiring/expired lots: none.")
    insights = res.get("insights") or []
    if insights:
        lines.append("Insights:")
        for item in insights:
            lines.append(
                f"  [{str(item.get('severity', '')).upper()}] {item.get('code', '')} — "
                f"{item.get('title', '')}: {item.get('detail', '')}")
    else:
        lines.append("Insights: none.")
    return "\n".join(lines) + "\n"


def _csv_safe(v):
    if not isinstance(v, str):
        return v
    if v.startswith(("=", "+", "-", "@", "\t", "\r")) and not re.fullmatch(r"-?\d+(\.\d+)?", v):
        return "'" + v
    return v


def export_analytics_json(result, path):
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".json"):
        out = os.path.join(str(out), "analytics.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2, default=str)
        fh.write("\n")
    return {"file": os.path.abspath(out), "rows": len((result or {}).get("daily") or [])}


def export_daily_csv(result, path):
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".csv"):
        out = os.path.join(str(out), "analytics-daily.csv")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    cols = ["date", "units_sold", "revenue", "cogs", "gross_profit", "qty_spoiled", "items_sold"]
    rows = (result or {}).get("daily") or []
    with open(out, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore", lineterminator="\r\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: _csv_safe(r.get(k)) for k in cols})
    return {"file": os.path.abspath(out), "rows": len(rows)}


def export_top_csv(result, path):
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".csv"):
        out = os.path.join(str(out), "analytics-top.csv")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    cols = ["upc", "description", "category", "db_slug", "vendor", "units_sold", "revenue",
            "cogs", "gross_profit", "margin_pct", "qty_spoiled", "on_hand", "srp", "cost"]
    rows = (result or {}).get("top_sellers") or []
    with open(out, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore", lineterminator="\r\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: _csv_safe(r.get(k)) for k in cols})
    return {"file": os.path.abspath(out), "rows": len(rows)}
