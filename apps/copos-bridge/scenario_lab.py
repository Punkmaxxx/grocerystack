"""Scenario Lab (desktop/local): read-only what-if projections.

Mirrors the web Worker linear-v1 model using Barcode Inventory stock, Spoilage
Tracker lots, CoPOS sales velocity/prices and the shared mapping registry.
Preview/export never change any live inventory, spoilage, CoPOS or price data.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import re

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
    def pct(key, aliases, lo, hi):
        val = r.get(key)
        if val is None:
            for a in aliases:
                if r.get(a) is not None:
                    val = r[a]
                    break
        n = _num(val, 0.0) if val is not None else 0.0
        return _r2(max(lo, min(hi, n)))
    h_raw = r.get("horizon_days", r.get("days", 14))
    horizon = jsnum.trunc_int(h_raw, 14)
    horizon = max(1, min(365, horizon or 14))
    slugs = r.get("db_slugs") or []
    if not isinstance(slugs, (list, tuple)):
        slugs = []
    slugs = list(dict.fromkeys(_clean(x, 120).lower() for x in slugs if _clean(x, 120)))[:50]
    return {
        "horizon_days": horizon,
        "demand_change_pct": pct("demand_change_pct", ("demand_pct",), -90, 500),
        "price_change_pct": pct("price_change_pct", ("price_pct",), -90, 500),
        "cost_change_pct": pct("cost_change_pct", ("cost_pct",), -90, 500),
        "shrink_change_pct": pct("shrink_change_pct", ("shrink_pct",), -100, 500),
        "category": _clean(r.get("category") or "", 120),
        "db_slugs": slugs,
    }


def params_text(params):
    p = normalize_params(params or {})
    def pct(v):
        return f"{'+' if v > 0 else ''}{v:g}%"
    return (f"{p['horizon_days']}-day horizon · demand {pct(p['demand_change_pct'])} · "
            f"SRP {pct(p['price_change_pct'])} · cost {pct(p['cost_change_pct'])} · "
            f"shrink/waste {pct(p['shrink_change_pct'])} · "
            f"category {p['category'] or 'all'} · aisles {', '.join(p['db_slugs']) if p['db_slugs'] else 'all'}")


def _canon(code):
    return nz.canonical_code(_clean(code).replace("'", "", 1))


def _daily_rate(item):
    if not item:
        return 0.0, "none"
    for field, days, label in (("sales_30d", 30, "30d"), ("sales_3mo", 90, "3mo"), ("sales_6mo", 180, "6mo")):
        v = _num(item.get(field), 0.0)
        if v > 0:
            return v / days, label
    return 0.0, "none"


def _matches_for(code, lots_by_canon, lots_by_raw, mapping=None):
    out = []
    seen = set()
    keys = []
    ck = _canon(code)
    if ck:
        keys.append(ck)
    keys.append(_clean(code))
    try:
        import mapping_registry as mr
        for alias in mr.alias_candidates(code, mapping):
            k = _canon(alias)
            if k:
                keys.append(k)
            keys.append(_clean(alias))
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


def _empty_totals():
    return {"items": 0, "units": 0.0, "revenue": 0.0, "cogs": 0.0, "gross_profit": 0.0,
            "spoilage_units": 0.0, "spoilage_cost_value": 0.0, "stockout_units": 0.0,
            "ending_stock": 0.0, "reorder_units": 0.0, "on_hand": 0.0,
            "units_baseline": 0.0, "revenue_baseline": 0.0, "cogs_baseline": 0.0,
            "gross_profit_baseline": 0.0, "spoilage_units_baseline": 0.0,
            "spoilage_cost_value_baseline": 0.0, "stockout_units_baseline": 0.0,
            "ending_stock_baseline": 0.0}


def _add_row(total, row):
    total["items"] += 1
    total["on_hand"] += row["on_hand"]
    total["units"] += row["scenario_units"]; total["units_baseline"] += row["baseline_units"]
    total["revenue"] += row["scenario_revenue"]; total["revenue_baseline"] += row["baseline_revenue"]
    total["cogs"] += row["scenario_cogs"]; total["cogs_baseline"] += row["baseline_cogs"]
    total["gross_profit"] += row["scenario_gross_profit"]; total["gross_profit_baseline"] += row["baseline_gross_profit"]
    total["spoilage_units"] += row["scenario_spoilage"]; total["spoilage_units_baseline"] += row["baseline_spoilage"]
    total["spoilage_cost_value"] += row["scenario_spoilage"] * row["scenario_cost"]
    total["spoilage_cost_value_baseline"] += row["baseline_spoilage"] * row["cost"]
    total["stockout_units"] += row["stockout_units"]; total["stockout_units_baseline"] += row["baseline_stockout_units"]
    total["ending_stock"] += row["ending_stock"]; total["ending_stock_baseline"] += row["baseline_ending_stock"]
    total["reorder_units"] += row["reorder_qty"]


def _finish_totals(t, scenario=False):
    if scenario:
        margin = (t["gross_profit"] / t["revenue"] * 100) if t["revenue"] > 0 else 0.0
        return {"items": t["items"], "on_hand": _r2(t["on_hand"]),
                "units": _r2(t["units"]), "revenue": _r2(t["revenue"]), "cogs": _r2(t["cogs"]),
                "gross_profit": _r2(t["gross_profit"]), "margin_pct": _r2(margin),
                "spoilage_units": _r2(t["spoilage_units"]), "spoilage_cost_value": _r2(t["spoilage_cost_value"]),
                "stockout_units": _r2(t["stockout_units"]), "ending_stock": _r2(t["ending_stock"]),
                "reorder_units": _r2(t["reorder_units"])}
    margin = (t["gross_profit_baseline"] / t["revenue_baseline"] * 100) if t["revenue_baseline"] > 0 else 0.0
    return {"items": t["items"], "on_hand": _r2(t["on_hand"]),
            "units": _r2(t["units_baseline"]), "revenue": _r2(t["revenue_baseline"]),
            "cogs": _r2(t["cogs_baseline"]), "gross_profit": _r2(t["gross_profit_baseline"]),
            "margin_pct": _r2(margin), "spoilage_units": _r2(t["spoilage_units_baseline"]),
            "spoilage_cost_value": _r2(t["spoilage_cost_value_baseline"]),
            "stockout_units": _r2(t["stockout_units_baseline"]), "ending_stock": _r2(t["ending_stock_baseline"]),
            "reorder_units": 0.0}


def _metric_delta(base, scen):
    out = {}
    for k in ("units", "revenue", "cogs", "gross_profit", "spoilage_units", "spoilage_cost_value",
              "stockout_units", "ending_stock", "reorder_units", "margin_pct", "items", "on_hand"):
        b = float(base.get(k, 0) or 0); s = float(scen.get(k, 0) or 0)
        out[k] = _r2(s - b)
        out[f"{k}_pct"] = _r2(((s - b) / abs(b)) * 100) if abs(b) > 0.00001 else None
    return out


def build_projection(catalog: dict | None, copos_items: list[dict] | None,
                     spoilage_rows: list[dict] | None, registry=None,
                     params=None, today=None, limit: int = 150) -> dict:
    p = normalize_params(params or {})
    today_date = _today(today)
    horizon = p["horizon_days"]
    demand_mul = 1 + p["demand_change_pct"] / 100
    price_mul = 1 + p["price_change_pct"] / 100
    cost_mul = 1 + p["cost_change_pct"] / 100
    shrink_mul = max(0.0, 1 + p["shrink_change_pct"] / 100)
    cat_filter = p["category"].lower()
    aisle_filter = set(p["db_slugs"])
    cap = max(1, min(500, int(limit or 150)))

    copos_items = copos_items or []
    active_items = [it for it in copos_items if _clean(it.get("active"), 10).upper() != "N"]
    by_raw, by_canon = sb._build_copos_matcher(active_items)
    lots_by_canon, lots_by_raw = {}, {}
    for raw_lot in spoilage_rows or []:
        if _clean(raw_lot.get("entry_mode")).lower() == "spoilage":
            continue
        if raw_lot.get("quantity") is not None:
            rem = max(0, jsnum.trunc_int(_num(raw_lot.get("quantity")) - _num(raw_lot.get("thrown_away"))))
        else:
            rem = max(0, jsnum.trunc_int(raw_lot.get("remaining", 0)))
        if rem <= 0:
            continue
        upc = _clean(raw_lot.get("upc"), 80)
        if not upc:
            continue
        expiry = _parse_day(raw_lot.get("expiration_date"))
        lot = {
            "upc": upc, "remaining": rem,
            "expiry": expiry, "expiration_date": expiry.isoformat() if expiry else "",
            "location": "shelf" if _clean(raw_lot.get("location")).lower() in ("shelf", "shelves") else "backstock",
            "days_left": (expiry - today_date).days if expiry else None,
        }
        lots_by_raw.setdefault(upc, []).append(lot)
        ck = _canon(upc)
        if ck:
            lots_by_canon.setdefault(ck, []).append(lot)

    rows_src = (catalog or {}).get("rows") or []
    primary = {}
    for prod in rows_src:
        cat = _clean(prod.get("category"), 120)
        slug = _clean(prod.get("db_slug") or prod.get("source_slug") or prod.get("source_db"), 120).lower()
        if cat_filter and cat.lower() != cat_filter:
            continue
        if aisle_filter and slug not in aisle_filter:
            continue
        upc = _clean(prod.get("upc"), 80)
        if not upc:
            continue
        key = _canon(upc)
        if not key:
            continue
        prev = primary.get(key)
        if prev is None:
            primary[key] = prod
            continue
        rank = lambda r: (_num(r.get("qty", r.get("quantity_on_hand")), 0) > 0,
                          _clean(r.get("db_slug") or r.get("source_slug")).lower() != "default",
                          bool(_clean(r.get("title") or r.get("description"))),
                          _num(r.get("qty", r.get("quantity_on_hand")), 0))
        if rank(prod) > rank(prev):
            primary[key] = prod

    def evaluate(prod, spoilage_only=False):
        upc = _clean(prod.get("upc"), 80)
        item, method = sb.match_copos_item(upc, by_raw, by_canon, mapping=registry)
        lots = [] if spoilage_only else _matches_for(upc, lots_by_canon, lots_by_raw, registry)
        lot_pool = (lots_by_canon.get(_canon(upc)) or lots_by_raw.get(upc) or []) if spoilage_only else lots
        expiring_lots = [l for l in lot_pool if l["days_left"] is not None and l["days_left"] <= horizon]
        expiring_units = sum(l["remaining"] for l in expiring_lots)
        known = sorted(l["expiration_date"] for l in expiring_lots
                       if l["expiration_date"] and l["expiration_date"] != UNKNOWN_EXPIRY)
        earliest = known[0] if known else ""
        days_left = (_parse_day(earliest) - today_date).days if earliest else None
        on_hand = jsnum.trunc_int(prod.get("remaining"), 0) if spoilage_only else max(
            0, jsnum.trunc_int(prod.get("qty", prod.get("quantity_on_hand")), 0))
        rate, basis = _daily_rate(item)
        scenario_rate = max(0.0, rate * demand_mul)
        srp_raw = prod.get("srp") if prod.get("srp") is not None else prod.get("price")
        if srp_raw is None and item:
            srp_raw = item.get("unit_srp")
        srp = _num(srp_raw)
        cost_raw = prod.get("cost")
        if cost_raw is None and item:
            cost_raw = item.get("unit_cost")
        cost = _num(cost_raw)
        scenario_srp = _r2(srp * price_mul)
        scenario_cost = _r2(cost * cost_mul)
        base_spoil_raw = _spoilage_at_risk(lot_pool, rate, horizon)
        scen_spoil_raw = _spoilage_at_risk(lot_pool, scenario_rate, horizon)
        base_spoil = min(expiring_units, max(0, jsnum.js_round(base_spoil_raw)))
        scen_spoil = min(expiring_units, max(0, jsnum.js_round(scen_spoil_raw * shrink_mul)))
        base_units = _r2(rate * horizon)
        scen_units = _r2(scenario_rate * horizon)
        base_rev = _r2(base_units * srp)
        scen_rev = _r2(scen_units * scenario_srp)
        base_cogs = _r2(base_units * cost)
        scen_cogs = _r2(scen_units * scenario_cost)
        base_gp = _r2(base_rev - base_cogs)
        scen_gp = _r2(scen_rev - scen_cogs)
        base_need = base_units + base_spoil
        scen_need = scen_units + scen_spoil
        base_stockout = max(0.0, _r2(base_need - on_hand))
        stockout = max(0.0, _r2(scen_need - on_hand))
        base_ending = max(0.0, _r2(on_hand - base_need))
        ending = max(0.0, _r2(on_hand - scen_need))
        saleable = max(0.0, on_hand - scen_spoil)
        reorder = max(0, int(math.ceil(scen_units - saleable - 0.000001)))
        desc = _clean(prod.get("title") or prod.get("description") or (item or {}).get("description") or upc, 160)
        return {
            "upc": upc, "description": desc, "brand": _clean(prod.get("brand"), 80),
            "category": _clean(prod.get("category"), 120) or "Uncategorized",
            "db_slug": _clean(prod.get("db_slug") or prod.get("source_slug") or prod.get("source_db"), 120).lower(),
            "copos_code": _clean((item or {}).get("code"), 80),
            "match_method": method or ("code" if item else ""),
            "on_hand": on_hand, "daily_rate": _r1(rate), "scenario_daily_rate": _r1(scenario_rate),
            "sales_basis": basis, "srp": _r2(srp), "cost": _r2(cost),
            "scenario_srp": scenario_srp, "scenario_cost": scenario_cost,
            "expiring_units": expiring_units, "earliest_expiry": earliest, "days_left": days_left,
            "baseline_units": base_units, "scenario_units": scen_units,
            "baseline_revenue": base_rev, "scenario_revenue": scen_rev,
            "baseline_cogs": base_cogs, "scenario_cogs": scen_cogs,
            "baseline_gross_profit": base_gp, "scenario_gross_profit": scen_gp,
            "baseline_spoilage": base_spoil, "scenario_spoilage": scen_spoil,
            "stockout_units": stockout, "baseline_stockout_units": base_stockout,
            "ending_stock": ending, "baseline_ending_stock": base_ending, "reorder_qty": reorder,
            "days_coverage_baseline": _r1(on_hand / rate) if rate > 0 else None,
            "days_coverage_scenario": _r1(on_hand / scenario_rate) if scenario_rate > 0 else None,
            "delta_units": _r2(scen_units - base_units), "delta_revenue": _r2(scen_rev - base_rev),
            "delta_gross_profit": _r2(scen_gp - base_gp),
            "delta_spoilage": scen_spoil - base_spoil,
            "spoilage_only": bool(spoilage_only),
        }

    rows_all = []
    if not cat_filter and not aisle_filter:
        for key, lots in lots_by_canon.items():
            if key in primary:
                continue
            rem = sum(l["remaining"] for l in lots)
            if rem <= 0:
                continue
            pseudo = {"upc": _clean(lots[0]["upc"], 80), "title": "", "category": "", "db_slug": "",
                      "remaining": rem}
            row = evaluate(pseudo, True)
            rows_all.append(row)
    for prod in primary.values():
        rows_all.append(evaluate(prod))

    base_total = _empty_totals()
    cat_map, aisle_map = {}, {}
    for row in rows_all:
        _add_row(base_total, row)
        ck = row["category"] or "Uncategorized"
        if ck not in cat_map:
            cat_map[ck] = _empty_totals()
        _add_row(cat_map[ck], row)
        ak = row["db_slug"] or "(no aisle)"
        if ak not in aisle_map:
            aisle_map[ak] = _empty_totals()
        _add_row(aisle_map[ak], row)
    baseline = _finish_totals(base_total, False)
    scenario = _finish_totals(base_total, True)
    delta = _metric_delta(baseline, scenario)

    def group_out(groups):
        out = []
        for name, t in groups.items():
            b = _finish_totals(t, False); s = _finish_totals(t, True)
            out.append({"name": name, "baseline": b, "scenario": s, "delta": _metric_delta(b, s)})
        out.sort(key=lambda g: (-abs(g["delta"]["gross_profit"]), g["name"].lower()))
        return out

    score = lambda r: (abs(r["delta_gross_profit"]) + r["scenario_spoilage"] * max(r["cost"], 0)
                       + r["stockout_units"] * max(r["srp"], 0))
    rows_sorted = sorted(rows_all, key=lambda r: (-score(r), r["description"].lower()))
    top_rows = rows_sorted[:cap]

    def pick(items, key, reverse=True, filt=None):
        vals = [r for r in rows_sorted if (filt(r) if filt else True)]
        vals.sort(key=key, reverse=reverse)
        return vals[:8]

    highlights = {
        "profit_up": sorted([r for r in rows_sorted if r["delta_gross_profit"] > 0],
                            key=lambda r: -r["delta_gross_profit"])[:5],
        "profit_down": sorted([r for r in rows_sorted if r["delta_gross_profit"] < 0],
                              key=lambda r: r["delta_gross_profit"])[:5],
        "spoilage_risks": sorted([r for r in rows_sorted if r["scenario_spoilage"] > 0],
                                 key=lambda r: -(r["scenario_spoilage"] * r["scenario_cost"]))[:8],
        "stockout_risks": sorted([r for r in rows_sorted if r["stockout_units"] > 0],
                                 key=lambda r: -r["stockout_units"])[:8],
        "reorder": sorted([r for r in rows_sorted if r["reorder_qty"] > 0],
                          key=lambda r: -r["reorder_qty"])[:8],
    }
    return {
        "model_version": "linear-v1",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "today": today_date.isoformat(),
        "params": p,
        "params_text": params_text(p),
        "assumptions": ("Read-only linear what-if model. No live inventory, spoilage, CoPOS or pricing data is changed. "
                        "Units = daily CoPOS sales rate × horizon × (1+demand%); Revenue = units × SRP × (1+price%); "
                        "COGS = units × cost × (1+cost%); spoilage at risk from expiring lots uses FEFO capacity × (1+shrink%); "
                        "stockout/reorder compare projected need to Barcode Inventory on-hand stock."),
        "baseline": baseline, "scenario": scenario, "delta": delta,
        "rows_total": len(rows_all), "rows_returned": len(top_rows),
        "rows": top_rows, "by_category": group_out(cat_map), "by_aisle": group_out(aisle_map),
        "highlights": highlights,
    }


def build_from_sources(catalog: dict, copos_db_path: str, spoilage_path: str | None = None,
                       params=None, today=None, limit: int = 150, mapping=None) -> dict:
    copos_items = sb.load_copos_items(copos_db_path)
    spoilage_rows = sb.load_spoilage_rows(spoilage_path)
    return build_projection(catalog, copos_items, spoilage_rows, registry=mapping,
                            params=params, today=today, limit=limit)


def scenario_text(projection: dict, max_rows: int = 15) -> str:
    p = projection.get("params") or {}
    b = projection.get("baseline") or {}; s = projection.get("scenario") or {}; d = projection.get("delta") or {}
    money = lambda v: f"${float(v or 0):.2f}"
    lines = ["SCENARIO LAB (read-only projection — no live data changed)",
             f"Scenario: {projection.get('params_text', params_text(p))}",
             f"Baseline: units {b.get('units', 0)}, revenue {money(b.get('revenue'))}, COGS {money(b.get('cogs'))}, "
             f"gross {money(b.get('gross_profit'))} ({b.get('margin_pct', 0)}%), spoilage {b.get('spoilage_units', 0)} u/"
             f"{money(b.get('spoilage_cost_value'))}, stockout {b.get('stockout_units', 0)} u",
             f"Scenario: units {s.get('units', 0)}, revenue {money(s.get('revenue'))}, COGS {money(s.get('cogs'))}, "
             f"gross {money(s.get('gross_profit'))} ({s.get('margin_pct', 0)}%), spoilage {s.get('spoilage_units', 0)} u/"
             f"{money(s.get('spoilage_cost_value'))}, stockout {s.get('stockout_units', 0)} u, reorder {s.get('reorder_units', 0)} u",
             f"Delta: units {d.get('units', 0):+g}, revenue {money(d.get('revenue'))}, gross {money(d.get('gross_profit'))}, "
             f"margin {d.get('margin_pct', 0):+g}ppt, spoilage {d.get('spoilage_units', 0):+g} u, stockout {d.get('stockout_units', 0):+g} u"]
    rows = projection.get("rows") or []
    if not rows:
        lines.append("No in-scope products with inventory data.")
        return "\n".join(lines) + "\n"
    lines.append(f"Top {min(len(rows), max_rows)} item(s) by impact ({projection.get('rows_total', len(rows))} total):")
    for r in rows[:max_rows]:
        lines.append(f"  {r['description'][:52]:<52} {str(r.get('db_slug') or '—'):<12} on_hand {r['on_hand']} "
                     f"rate {r['daily_rate']}/d units {r['baseline_units']}→{r['scenario_units']} "
                     f"GP {money(r['baseline_gross_profit'])}→{money(r['scenario_gross_profit'])} "
                     f"spoilage {r['baseline_spoilage']}→{r['scenario_spoilage']} reorder {r['reorder_qty']}")
    return "\n".join(lines) + "\n"


def _csv_safe(v):
    if not isinstance(v, str):
        return v
    if v.startswith(("=", "+", "-", "@", "\t", "\r")) and not re.fullmatch(r"-?\d+(\.\d+)?", v):
        return "'" + v
    return v


def export_projection_json(projection: dict, path: str, meta: dict | None = None) -> dict:
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".json"):
        out = os.path.join(str(out), "scenario-lab-projection.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    payload = dict(meta or {})
    payload["projection"] = projection
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    return {"file": os.path.abspath(out), "rows": len(projection.get("rows") or [])}


def export_rows_csv(projection: dict, path: str) -> dict:
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".csv"):
        out = os.path.join(str(out), "scenario-lab-rows.csv")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    cols = ["upc", "description", "brand", "category", "db_slug", "copos_code", "on_hand", "daily_rate",
            "sales_basis", "srp", "cost", "scenario_srp", "scenario_cost", "earliest_expiry", "days_left",
            "expiring_units", "baseline_units", "scenario_units", "baseline_revenue", "scenario_revenue",
            "baseline_gross_profit", "scenario_gross_profit", "baseline_spoilage", "scenario_spoilage",
            "baseline_stockout_units", "stockout_units", "baseline_ending_stock", "ending_stock",
            "reorder_qty", "days_coverage_baseline", "days_coverage_scenario"]
    with open(out, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for row in projection.get("rows") or []:
            writer.writerow({k: _csv_safe(v) for k, v in row.items()})
    return {"file": os.path.abspath(out), "rows": len(projection.get("rows") or [])}
