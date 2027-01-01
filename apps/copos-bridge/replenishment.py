"""Replenishment & par suggestions (desktop/local): read-only recommendations.

Mirrors the web Worker `par-v1` model: Barcode Inventory stock + Spoilage lots
+ CoPOS sales/movement velocity/prices (via copos-bridge/simulator) with an
explicit inventory-only fallback when no sales velocity is available.
Suggestions never modify stock, orders, prices, CoPOS or batches.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import re
from collections import defaultdict

import normalize as nz
import sell_by as sb
import jsnum

UNKNOWN_EXPIRY = "9999-12-31"


def _clean(value, max_len=200):
    return nz.clean_text(value)[:max_len]


def _num(value, default=0.0):
    n = nz.parse_number(value)
    return default if n is None else float(n)


def _r2(v):
    return jsnum.r2(v)


def _r1(v):
    return jsnum.r1(v)


def _clamp_int(raw, lo, hi, fallback):
    n = jsnum.trunc_int(_num(raw, fallback), fallback)
    return max(lo, min(hi, n))


def _parse_day(value):
    s = _clean(value, 10)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        return None


def _today(value=None):
    if value:
        d = _parse_day(value)
        if d:
            return d
    return dt.datetime.now(dt.timezone.utc).date()


def normalize_params(raw=None):
    r = raw if isinstance(raw, dict) else {}
    lead = _clamp_int(r.get("lead_days", r.get("lead_time_days", r.get("lead", 3))), 0, 60, 3)
    safety = _clamp_int(r.get("safety_days", r.get("safety_stock_days", r.get("safety", 3))), 0, 60, 3)
    par = _clamp_int(r.get("par_days", r.get("par_cover_days", r.get("par", 10))), 1, 120, 10)
    fb_par = _clamp_int(r.get("fallback_par_units", r.get("fallback_par", 6)), 1, 1000, 6)
    fb_floor = _clamp_int(r.get("fallback_reorder_floor", r.get("fallback_floor", 2)), 0, 998, 2)
    slugs = r.get("db_slugs") or []
    if isinstance(slugs, str):
        slugs = slugs.split(",")
    if not isinstance(slugs, (list, tuple)):
        slugs = []
    slugs = list(dict.fromkeys(_clean(x, 120).lower() for x in slugs if _clean(x, 120)))[:50]
    return {
        "lead_days": lead, "safety_days": safety, "par_days": par,
        "fallback_par_units": fb_par, "fallback_reorder_floor": fb_floor,
        "category": _clean(r.get("category") or "", 120),
        "vendor": _clean(r.get("vendor") or "", 120),
        "db_slugs": slugs,
    }


def params_text(params):
    p = normalize_params(params or {})
    par_eff = max(p["par_days"], p["lead_days"] + p["safety_days"] + 1)
    return (f"lead {p['lead_days']}d · safety {p['safety_days']}d · par cover {par_eff}d"
            f" · fallback par {p['fallback_par_units']}u / floor {p['fallback_reorder_floor']}u"
            f" · category {p['category'] or 'all'} · vendor {p['vendor'] or 'all'}"
            f" · aisles {', '.join(p['db_slugs']) if p['db_slugs'] else 'all'}")


def _canon(code):
    return sb._canonical_key(code)


def _lots_for(code, lots_by_canon, lots_by_raw, mapping=None):
    out, seen = [], set()
    keys = [_clean(code)]
    ck = _canon(code)
    if ck:
        keys.insert(0, ck)
    try:
        import mapping_registry as mr
        for alias in mr.alias_candidates(code, mapping):
            keys.append(_clean(alias))
            k = _canon(alias)
            if k:
                keys.append(k)
    except Exception:
        pass
    for k in keys:
        for lot in (lots_by_raw.get(k) or []) + (lots_by_canon.get(k) or []):
            ident = (lot["upc"], lot["expiration_date"], lot["remaining"], lot["location"])
            if ident not in seen:
                seen.add(ident)
                out.append(lot)
    return out


def _spoilage_at_risk(lots, rate, horizon):
    in_window = sorted([l for l in lots if l["expiry"] and l["expiration_date"] != UNKNOWN_EXPIRY
                        and l["days_left"] is not None and l["days_left"] <= horizon],
                       key=lambda l: l["days_left"])
    if not in_window:
        return 0.0
    risk = 0.0
    used = 0.0
    for lot in in_window:
        capacity = rate * max(0, lot["days_left"])
        available = max(0.0, capacity - used)
        sold = min(float(lot["remaining"]), available)
        risk += float(lot["remaining"]) - sold
        used += sold
    return max(0.0, risk)


def _velocity_for(item, recent_sales, key):
    recent = _num((recent_sales or {}).get(key), 0.0)
    if recent > 0:
        return {"rate": recent / 30.0, "basis": "movement_30d",
                "source": "copos_daily_movement_30d", "confidence": "high"}
    if item:
        for field, days, label in (("sales_30d", 30, "30d"), ("sales_3mo", 90, "3mo"), ("sales_6mo", 180, "6mo")):
            v = _num(item.get(field), 0.0)
            if v > 0:
                return {"rate": v / days, "basis": label, "source": f"copos_items_{label}",
                        "confidence": "high" if label == "30d" else "medium"}
    return {"rate": 0.0, "basis": "none", "source": "inventory_only_fallback", "confidence": "low"}


def build_replenishment_suggestions(products, copos_items, spoilage_rows, recent_sales=None,
                                    registry=None, params=None, today=None, limit=300):
    p = normalize_params(params or {})
    today_date = _today(today)
    lead, safety = p["lead_days"], p["safety_days"]
    par_days = max(p["par_days"], lead + safety + 1)
    horizon = max(par_days, lead + safety)
    cat_filter = p["category"].lower()
    vendor_filter = p["vendor"].lower()
    aisle_filter = set(p["db_slugs"])
    cap = _clamp_int(limit, 1, 1000, 300)

    active_items = [it for it in (copos_items or [])
                    if _clean(it.get("active"), 10).upper() != "N"]
    by_raw, by_canon = sb._build_copos_matcher(active_items)
    lots_by_canon, lots_by_raw = defaultdict(list), defaultdict(list)
    for raw_lot in spoilage_rows or []:
        if _clean(raw_lot.get("entry_mode")).lower() == "spoilage":
            continue
        if int(_num(raw_lot.get("deleted"), 0)) != 0:
            continue
        if raw_lot.get("quantity") is None and raw_lot.get("remaining") is not None:
            rem = max(0, jsnum.trunc_int(_num(raw_lot.get("remaining"))))
        else:
            rem = max(0, jsnum.trunc_int(_num(raw_lot.get("quantity")) - _num(raw_lot.get("thrown_away"))))
        if rem <= 0:
            continue
        upc = _clean(raw_lot.get("upc"), 80)
        if not upc:
            continue
        expiry = _parse_day(raw_lot.get("expiration_date"))
        lot = {
            "upc": upc, "remaining": rem, "expiry": expiry,
            "expiration_date": expiry.isoformat() if expiry else "",
            "location": "shelf" if _clean(raw_lot.get("location")).lower() in ("shelf", "shelves") else "backstock",
            "days_left": (expiry - today_date).days if expiry else None,
        }
        lots_by_raw[upc].append(lot)
        ck = _canon(upc)
        if ck:
            lots_by_canon[ck].append(lot)

    primary = {}
    for product in products or []:
        cat = _clean(product.get("category"), 120)
        if cat_filter and cat.lower() != cat_filter:
            continue
        vendor = _clean(product.get("vendor"), 120)
        if vendor_filter and vendor.lower() != vendor_filter:
            continue
        slug = _clean(product.get("db_slug") or product.get("source_slug") or product.get("source_db"), 120).lower()
        if aisle_filter and slug not in aisle_filter:
            continue
        upc = _clean(product.get("upc"), 80)
        if not upc:
            continue
        key = _canon(upc)
        if not key:
            continue
        prev = primary.get(key)
        if prev is None:
            primary[key] = product
            continue

        def rank(r):
            qty = _num(r.get("quantity_on_hand", r.get("qty")), 0)
            slug_r = _clean(r.get("db_slug") or r.get("source_slug")).lower()
            return (qty > 0, slug_r != "default", bool(_clean(r.get("title") or r.get("description"))), qty)
        if rank(product) > rank(prev):
            primary[key] = product

    rows = []
    for product in primary.values():
        upc = _clean(product.get("upc"), 80)
        key = _canon(upc)
        item, method = sb.match_copos_item(upc, by_raw, by_canon, mapping=registry)
        lots = _lots_for(upc, lots_by_canon, lots_by_raw, registry)
        expiring_lots = [l for l in lots if l["days_left"] is not None and l["days_left"] <= horizon]
        expiring_units = sum(l["remaining"] for l in expiring_lots)
        known = sorted(l["expiration_date"] for l in expiring_lots
                       if l["expiration_date"] and l["expiration_date"] != UNKNOWN_EXPIRY)
        earliest = known[0] if known else ""
        days_left = (_parse_day(earliest) - today_date).days if earliest else None
        on_hand = jsnum.trunc_int(_num(product.get("quantity_on_hand", product.get("qty")), 0), 0)
        shelf = product.get("shelf_stock")
        back = product.get("back_stock")
        shelf_n = None if shelf in (None, "") else jsnum.trunc_int(_num(shelf))
        back_n = None if back in (None, "") else jsnum.trunc_int(_num(back))
        srp_raw = product.get("srp") if product.get("srp") is not None else product.get("price")
        if srp_raw is None and item:
            srp_raw = item.get("unit_srp")
        srp = _num(srp_raw)
        cost_raw = product.get("cost")
        if cost_raw is None and item:
            cost_raw = item.get("unit_cost")
        cost = _num(cost_raw)
        vel = _velocity_for(item, recent_sales or {}, key)
        rate = vel["rate"]
        base = {
            "upc": upc,
            "description": _clean(product.get("title") or product.get("description") or (item or {}).get("description") or upc, 160),
            "brand": _clean(product.get("brand"), 80), "vendor": _clean(product.get("vendor"), 120),
            "category": _clean(product.get("category"), 120) or "Uncategorized",
            "db_slug": _clean(product.get("db_slug") or product.get("source_slug") or product.get("source_db"), 120).lower(),
            "copos_code": _clean((item or {}).get("code"), 80),
            "match_method": method or ("code" if item else ""),
            "on_hand": on_hand, "shelf_stock": shelf_n, "back_stock": back_n,
            "srp": _r2(srp), "cost": _r2(cost),
            "expiring_units": expiring_units, "earliest_expiry": earliest, "days_left": days_left,
        }
        if on_hand < 0:
            par_suggestion = math.ceil(rate * par_days) if rate > 0 else p["fallback_par_units"]
            rop = math.ceil(rate * (lead + safety)) if rate > 0 else p["fallback_reorder_floor"]
            spoil_risk = min(max(0, on_hand), jsnum.js_round(_spoilage_at_risk(lots, rate, horizon)))
            row = {**base, "usable_stock": 0, "spoilage_risk": spoil_risk,
                   "daily_rate": _r1(rate), "velocity_basis": vel["basis"], "velocity_source": vel["source"],
                   "confidence": "low", "days_of_supply": None, "usable_days_supply": None,
                   "reorder_point": rop, "par_suggestion": par_suggestion, "par_days_effective": par_days,
                   "projected_stock_at_delivery": 0, "suggested_order": 0, "estimated_order_cost": 0,
                   "status": "count_first", "priority": "high",
                   "action": "Fix negative stock count first — do not order until counted",
                   "reasons": ["negative_stock"], "needs_count": True}
        elif rate <= 0:
            par_suggestion = p["fallback_par_units"]
            rop = p["fallback_reorder_floor"]
            spoil_risk = min(on_hand, jsnum.js_round(_spoilage_at_risk(lots, 0, horizon)))
            usable = max(0, on_hand - spoil_risk)
            low = on_hand <= rop
            order_qty = 0
            if on_hand <= 0:
                status, priority = "order_now", "medium"
                action = "Out of stock — inventory-only fallback (no sales velocity); verify demand"
                order_qty = max(1, par_suggestion - usable)
            elif low:
                status, priority = "order_now", "medium"
                action = "Low stock — inventory-only fallback (no sales velocity); verify demand"
                order_qty = max(0, par_suggestion - usable)
            elif spoil_risk >= on_hand * 0.5 and on_hand > 0:
                status, priority = "watch", "medium"
                action = "Expiring/low-velocity stock — do not order; markdown or rotate first"
            elif on_hand > par_suggestion * 2:
                status, priority = "overstock", "low"
                action = "Overstock vs fallback par — no order"
            else:
                status, priority = "no_order", "low"
                action = "No order needed (inventory-only fallback; stock above floor)"
            reasons = ["inventory_only_fallback"]
            if low:
                reasons.append("below_fallback_floor")
            if spoil_risk > 0:
                reasons.append("expiring_stock")
            if on_hand > par_suggestion * 2:
                reasons.append("overstock_vs_par")
            row = {**base, "usable_stock": usable, "spoilage_risk": spoil_risk,
                   "daily_rate": 0, "velocity_basis": "none", "velocity_source": "inventory_only_fallback",
                   "confidence": "low", "days_of_supply": None, "usable_days_supply": None,
                   "reorder_point": rop, "par_suggestion": par_suggestion, "par_days_effective": None,
                   "projected_stock_at_delivery": usable, "suggested_order": order_qty,
                   "estimated_order_cost": _r2(order_qty * cost),
                   "status": status, "priority": priority, "action": action, "reasons": reasons}
        else:
            rop = max(1, math.ceil(rate * (lead + safety)))
            par_suggestion = max(rop, math.ceil(rate * par_days))
            spoil_risk = min(on_hand, jsnum.js_round(_spoilage_at_risk(lots, rate, horizon)))
            usable = max(0, on_hand - spoil_risk)
            projected = max(0.0, _r2(usable - rate * lead))
            days_supply = _r1(on_hand / rate)
            usable_days = _r1(usable / rate)
            below = usable <= rop
            projected_short = (projected <= 0 and usable > 0) or on_hand <= 0
            order_qty = 0
            if on_hand <= 0:
                status, priority = "order_now", "urgent"
                action = "Out of stock — order now"
                order_qty = max(1, math.ceil(par_suggestion - projected))
            elif below:
                status = "order_now"
                priority = "urgent" if (usable_days <= lead or projected <= 0) else "high"
                action = ("Order now — stock will not cover lead time" if usable_days <= lead
                          else "Order now — below reorder point")
                order_qty = max(1, math.ceil(par_suggestion - projected))
            elif spoil_risk >= on_hand * 0.5 and on_hand > 0:
                status, priority = "watch", "medium"
                action = "High spoilage risk — do not order; sell by/markdown first"
            elif on_hand > par_suggestion * 1.5:
                status, priority = "overstock", "low"
                action = "Overstock vs par — no order"
            else:
                status, priority = "no_order", "low"
                action = "Stock above reorder point — no order"
            reasons = []
            if on_hand <= 0:
                reasons.append("out_of_stock")
            if below:
                reasons.append("below_reorder_point")
            if usable_days <= lead:
                reasons.append("lead_time_risk")
            if spoil_risk > 0:
                reasons.append("expiring_stock")
            if on_hand > par_suggestion * 1.5:
                reasons.append("overstock_vs_par")
            if projected_short:
                reasons.append("stockout_before_delivery")
            row = {**base, "usable_stock": usable, "spoilage_risk": spoil_risk,
                   "daily_rate": _r1(rate), "velocity_basis": vel["basis"], "velocity_source": vel["source"],
                   "confidence": vel["confidence"], "days_of_supply": days_supply,
                   "usable_days_supply": usable_days, "reorder_point": rop,
                   "par_suggestion": par_suggestion, "par_days_effective": par_days,
                   "projected_stock_at_delivery": projected, "suggested_order": order_qty,
                   "estimated_order_cost": _r2(order_qty * cost),
                   "status": status, "priority": priority, "action": action, "reasons": reasons}
        rows.append(row)

    status_order = {"order_now": 0, "count_first": 1, "watch": 2, "overstock": 3, "no_order": 4}
    prio_order = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
    rows.sort(key=lambda r: (status_order.get(r["status"], 9), prio_order.get(r["priority"], 9),
                             -(r["suggested_order"] * (r["cost"] or 1)),
                             (r["description"] + r["upc"]).lower()))

    by_status, by_priority, by_velocity, by_category, by_aisle = defaultdict(int), defaultdict(int), defaultdict(int), defaultdict(int), defaultdict(int)
    by_vendor = {}
    order_lines = order_units = 0
    estimated_cost = 0.0
    for r in rows:
        by_status[r["status"]] += 1
        by_priority[r["priority"]] += 1
        by_velocity[r["velocity_source"]] += 1
        by_category[r["category"] or "Uncategorized"] += 1
        by_aisle[r["db_slug"] or "(no aisle)"] += 1
        vendor = r["vendor"] or "(no vendor)"
        v = by_vendor.setdefault(vendor, {"items": 0, "order_lines": 0,
                                          "suggested_order": 0, "estimated_cost": 0.0})
        v["items"] += 1
        if r["suggested_order"] > 0:
            order_lines += 1
            order_units += r["suggested_order"]
            estimated_cost = _r2(estimated_cost + r["suggested_order"] * r["cost"])
            v["order_lines"] += 1
            v["suggested_order"] += r["suggested_order"]
            v["estimated_cost"] = _r2(v["estimated_cost"] + r["suggested_order"] * r["cost"])
    vendors = sorted(({"name": name, **v} for name, v in by_vendor.items()),
                     key=lambda v: (-v["estimated_cost"], -v["items"], v["name"].lower()))
    summary = {
        "items_in_scope": len(rows), "order_lines": order_lines, "order_units": order_units,
        "estimated_order_cost": estimated_cost, "by_status": dict(by_status),
        "by_priority": dict(by_priority), "by_velocity_source": dict(by_velocity),
        "by_category": dict(by_category), "by_aisle": dict(by_aisle), "by_vendor": by_vendor,
        "vendors_with_orders": sum(1 for v in vendors if v["order_lines"] > 0),
        "velocity_sources": len(by_velocity),
    }
    top_rows = rows[:cap]
    return {
        "model_version": "par-v1",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "today": today_date.isoformat(),
        "params": p, "params_text": params_text(p),
        "assumptions": ("Read-only replenishment suggestion. Never changes stock, orders, prices or CoPOS data. "
                        "When CoPOS sales/movement velocity is available: ROP = ceil(daily rate × (lead+safety days)); "
                        "par = ceil(daily rate × max(par days, lead+safety+1)); order up to par minus projected usable stock at delivery; "
                        "usable stock = on-hand minus FEFO expiring-lot spoilage risk. Without velocity: inventory-only fallback "
                        f"(par {p['fallback_par_units']}u, floor {p['fallback_reorder_floor']}u) and low confidence. "
                        "Negative stock is flagged count-first."),
        "summary": summary, "rows_total": len(rows), "rows_returned": len(top_rows),
        "rows": top_rows, "vendors": vendors,
    }


def build_from_sources(catalog: dict, copos_db_path: str | None, spoilage_path: str | None = None,
                       params=None, today=None, limit: int = 300, mapping=None, store=None,
                       recent_sales=None) -> dict:
    copos_items = []
    if copos_db_path:
        try:
            copos_items = sb.load_copos_items(copos_db_path)
        except Exception:
            copos_items = []
    spoilage_rows = sb.load_spoilage_rows(spoilage_path)
    if recent_sales is None and store is not None:
        try:
            today_iso = _today(today).isoformat()
            recent_sales = sb.recent_sales_from_store(store, today_iso)
        except Exception:
            recent_sales = {}
    return build_replenishment_suggestions(
        (catalog or {}).get("rows") or [], copos_items, spoilage_rows,
        recent_sales=recent_sales or {}, registry=mapping, params=params, today=today, limit=limit)


def replenishment_text(result: dict, max_rows: int = 30) -> str:
    s = result.get("summary") or {}
    lines = [
        "REPLENISHMENT & PAR SUGGESTIONS (read-only — no live data changed)",
        f"Scenario: {result.get('params_text', '')}",
        f"Items {s.get('items_in_scope', 0)} · order lines {s.get('order_lines', 0)} · "
        f"order units {s.get('order_units', 0)} · est cost ${float(s.get('estimated_order_cost', 0)):.2f} · "
        f"vendors with orders {s.get('vendors_with_orders', 0)}",
        "Status: " + (", ".join(f"{k}={v}" for k, v in (s.get("by_status") or {}).items()) or "none") +
        " · sources: " + (", ".join(f"{k}={v}" for k, v in (s.get("by_velocity_source") or {}).items()) or "none"),
    ]
    vendors = [v for v in (result.get("vendors") or []) if v.get("order_lines")]
    if vendors:
        lines.append("Vendors to order:")
        for v in vendors[:15]:
            lines.append(f"  {v['name'][:36]:<36} lines {v['order_lines']} units {v['suggested_order']} est ${float(v['estimated_cost']):.2f}")
    rows = result.get("rows") or []
    if not rows:
        lines.append("No in-scope products found.")
        return "\n".join(lines) + "\n"
    lines.append(f"Top {min(len(rows), max_rows)} of {result.get('rows_total', len(rows))} item(s):")
    for r in rows[:max_rows]:
        lines.append(f"  [{r['priority'].upper():<6}] {r['status']:<10} {r['description'][:42]:<42} "
                     f"{str(r.get('db_slug') or '—'):<11} on_hand {r['on_hand']} usable {r['usable_stock']} "
                     f"rate {r['daily_rate']}/d ({r['velocity_source']}) ROP {r['reorder_point']} "
                     f"par {r['par_suggestion']} order {r['suggested_order']} (${float(r['estimated_order_cost']):.2f}) — {r['action']}")
    return "\n".join(lines) + "\n"


def _csv_safe(v):
    if not isinstance(v, str):
        return v
    if v.startswith(("=", "+", "-", "@", "\t", "\r")) and not re.fullmatch(r"-?\d+(\.\d+)?", v):
        return "'" + v
    return v


def export_replenishment_json(result: dict, path: str) -> dict:
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".json"):
        out = os.path.join(str(out), "replenishment-suggestions.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
        fh.write("\n")
    return {"file": os.path.abspath(out), "rows": len(result.get("rows") or [])}


def export_replenishment_csv(result: dict, path: str) -> dict:
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".csv"):
        out = os.path.join(str(out), "replenishment-suggestions.csv")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    cols = ["upc", "description", "brand", "vendor", "category", "db_slug", "copos_code", "match_method",
            "on_hand", "shelf_stock", "back_stock", "usable_stock", "spoilage_risk", "expiring_units",
            "earliest_expiry", "days_left", "daily_rate", "velocity_basis", "velocity_source", "confidence",
            "days_of_supply", "usable_days_supply", "reorder_point", "par_suggestion", "par_days_effective",
            "projected_stock_at_delivery", "suggested_order", "estimated_order_cost", "srp", "cost",
            "status", "priority", "action", "reasons"]
    with open(out, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for r in result.get("rows") or []:
            row = {k: _csv_safe(v) for k, v in r.items()}
            if isinstance(row.get("reasons"), list):
                row["reasons"] = ";".join(row["reasons"])
            writer.writerow(row)
    return {"file": os.path.abspath(out), "rows": len(result.get("rows") or [])}
