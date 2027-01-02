"""Sell-by risk and replenishment insight from CoPOS + inventory + spoilage.

Read-only report that joins the three systems:

* CoPOS item/sales data (``sales_6mo``, ``date_last_sold``) and, when available,
  recent daily movement periods (``sales_30d``) from the staging store;
* Barcode Inventory stock (on-hand, shelf/back split, aisle database);
* Spoilage Tracker stock lots (remaining quantity, earliest expiration date).

It answers the manager's practical questions:

* Which lots are already expired or will expire inside the risk window?
* How much of that stock is unlikely to sell before expiry?
* Which items are overstocked relative to sales velocity, or out of stock and
  need replenishment?

No database is written.  The same pure scoring rules are mirrored in
``spoilage-tracker/web/public/co-pos/lib/sell_by.js``.
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

import mapping_registry as mr
import normalize as nz
import jsnum
import translator as tr

UNKNOWN_EXPIRY = "9999-12-31"


def _float(value, default=0.0):
    try:
        return float(value if value not in (None, "") else default)
    except (TypeError, ValueError):
        return float(default)


def _clean(value):
    return str("" if value is None else value).strip()


def _parse_day(value):
    s = _clean(value)[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _today(today=None) -> str:
    if today:
        d = _parse_day(today)
        if d:
            return d.isoformat()
    return datetime.now(timezone.utc).date().isoformat()


def _canonical_key(code):
    raw = _clean(code).replace("'", "")
    return nz.canonical_code(raw) if raw else ""


def _candidate_keys(code, mapping=None):
    raw = _clean(code).replace("'", "")
    if not raw:
        return []
    seen = []
    for c in tr._lookup_code_candidates(raw):
        if c and c not in seen:
            seen.append(c)
    key = nz.canonical_code(raw)
    if key and key not in seen:
        seen.append(key)
    for c in nz.plu_crosscheck_plu_keys(raw):
        if c not in seen:
            seen.append(c)
    for c in mr.alias_candidates(raw, mapping):
        if c and c not in seen:
            seen.append(c)
        k = nz.canonical_code(c)
        if k and k not in seen:
            seen.append(k)
    return seen


def _table_columns(conn, table):
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def load_copos_items(copos_db_path: str) -> list[dict]:
    """Read-only load of CoPOS item rows (``items`` or ``copos_items``)."""
    path = os.path.abspath(os.path.expanduser(str(copos_db_path or "")))
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"CoPOS SQLite database not found: {copos_db_path}")
    conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        table = "items" if _table_columns(conn, "items") else (
            "copos_items" if _table_columns(conn, "copos_items") else "")
        if not table:
            raise ValueError("Not a CoPOS items database (missing items table).")
        cols = _table_columns(conn, table)
        code_col = "code" if "code" in cols else "item_code"
        rows = []
        for raw in conn.execute(f"SELECT * FROM {table}").fetchall():
            d = dict(raw)
            code = _clean(d.get(code_col) or d.get("item_code") or d.get("code"))
            rows.append({
                "code": code,
                "alt_code": _clean(d.get("alt_code")),
                "description": _clean(d.get("description")),
                "category_code": _clean(d.get("category_code")),
                "department": _clean(d.get("department")),
                "location": _clean(d.get("location")),
                "unit_srp": nz.parse_number(d.get("unit_srp")),
                "unit_cost": nz.parse_number(d.get("unit_cost")),
                "qty_on_hand": nz.parse_number(d.get("qty_on_hand")),
                "reorder_level": nz.parse_number(d.get("reorder_level")),
                "expiry_days": nz.parse_number(d.get("expiry_days")),
                "active": _clean(d.get("active")),
                "sales_6mo": nz.parse_number(d.get("sales_6mo")),
                "sales_3mo": nz.parse_number(d.get("sales_3mo")),
                "sales_30d": nz.parse_number(d.get("sales_30d")),
                "date_last_sold": nz.parse_date_iso(d.get("date_last_sold", "")),
            })
        return rows
    finally:
        conn.close()


def load_spoilage_rows(spoilage_path: str | None) -> list[dict]:
    """Read-only active Spoilage Tracker stock lots (excludes spoilage markers)."""
    if not spoilage_path or not os.path.isfile(str(spoilage_path)):
        return []
    path = os.path.abspath(str(spoilage_path))
    try:
        conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return []
    try:
        cols = _table_columns(conn, "expirations")
        if not {"upc", "expiration_date", "quantity"} <= cols:
            return []
        fields = ["upc", "expiration_date", "quantity"]
        for extra in ("thrown_away", "location", "entry_mode", "deleted",
                      "source_db", "updated_at", "recorded_at"):
            if extra in cols:
                fields.append(extra)
        where = " WHERE COALESCE(deleted, 0) = 0" if "deleted" in cols else ""
        out = []
        for raw in conn.execute(
                f"SELECT {', '.join(fields)} FROM expirations{where}").fetchall():
            d = dict(raw)
            if "entry_mode" in cols and _clean(d.get("entry_mode")).lower() == "spoilage":
                continue
            rem = max(0, int(_float(d.get("quantity")) - _float(d.get("thrown_away"))))
            if rem <= 0:
                continue
            expiry = _parse_day(d.get("expiration_date"))
            out.append({
                "upc": _clean(d.get("upc")),
                "expiration_date": expiry.isoformat() if expiry else "",
                "remaining": rem,
                "location": "shelf" if _clean(d.get("location")).lower() in ("shelf", "shelves") else "backstock",
                "entry_mode": _clean(d.get("entry_mode")).lower() or "delivery",
            })
        return out
    finally:
        conn.close()


def _normalize_spoilage_rows(spoilage_rows) -> list[dict]:
    """Filter spoilage markers/deleted rows and normalize remaining/expiry/location."""
    out = []
    for raw_lot in spoilage_rows or []:
        lot = raw_lot
        if not isinstance(lot, dict):
            try:
                lot = dict(lot)
            except (TypeError, ValueError):
                continue
        entry_mode = _clean(lot.get("entry_mode")).lower() or "delivery"
        if entry_mode == "spoilage":
            continue
        if int(_float(lot.get("deleted"), 0)) != 0:
            continue
        upc = _clean(lot.get("upc"))
        if not upc:
            continue
        if lot.get("quantity") is not None:
            rem = max(0, int(_float(lot.get("quantity")) - _float(lot.get("thrown_away"))))
        else:
            rem = max(0, int(_float(lot.get("remaining"))))
        if rem <= 0:
            continue
        expiry = _parse_day(lot.get("expiration_date"))
        location = ("shelf" if _clean(lot.get("location")).lower() in ("shelf", "shelves")
                    else "backstock")
        out.append({
            "upc": upc,
            "expiration_date": expiry.isoformat() if expiry else "",
            "remaining": rem,
            "location": location,
            "entry_mode": entry_mode,
        })
    return out


def recent_sales_from_store(store, today: str | None = None) -> dict[str, float]:
    """Sum Qty Sold from recent staged daily movement periods (last 30 days)."""
    today_d = _parse_day(_today(today))
    if today_d is None or store is None:
        return {}
    cutoff = (today_d - timedelta(days=30)).isoformat()
    out: dict[str, float] = {}
    try:
        for row in store.daily_movement_rows():
            period_end = _clean(dict(row).get("period_end"))[:10]
            if not period_end or period_end < cutoff or period_end > today_d.isoformat():
                continue
            d = dict(row)
            code = _clean(d.get("item_code") or d.get("code"))
            key = _canonical_key(code)
            if not key:
                continue
            out[key] = out.get(key, 0.0) + _float(d.get("qty_sold"))
    except Exception:
        return {}
    return out


def _build_copos_matcher(items):
    by_raw: dict[str, tuple[dict, str]] = {}
    by_canonical: dict[str, dict] = {}
    for item in items:
        for field in ("code", "alt_code"):
            raw = _clean(item.get(field))
            if not raw:
                continue
            by_raw.setdefault(raw, (item, field))
            # CoPOS codes may be stored with leading apostrophe or as plain
            # digits; also index canonical forms for exact/GTIN/PLU fallback.
            bare = raw.lstrip("'").strip()
            by_raw.setdefault(bare, (item, field))
            key = nz.canonical_code(bare)
            if key:
                by_canonical.setdefault(key, item)
    return by_raw, by_canonical


def match_copos_item(code, by_raw, by_canonical, mapping=None):
    raw = _clean(code).replace("'", "")
    if not raw:
        return None, ""
    standard = set(tr._lookup_standard_candidates(raw))
    for cand in _candidate_keys(raw, mapping):
        hit = by_raw.get(cand)
        if hit is not None:
            item, field = hit
            method = ("alt_code" if field == "alt_code" else "code")
            if cand not in standard and cand != raw:
                method = "plu_suffix"
            return item, method
        key = nz.canonical_code(cand)
        if key and key in by_canonical:
            method = "code" if key == nz.canonical_code(raw) else "plu_suffix"
            return by_canonical[key], method
    return None, ""


def _spoil_group_for(candidates, lots_by_canonical, lots_by_raw):
    seen = set()
    out = []
    for c in candidates:
        raw = _clean(c)
        key = nz.canonical_code(raw)
        pool = []
        if raw in lots_by_raw:
            pool.extend(lots_by_raw[raw])
        if key in lots_by_canonical:
            pool.extend(lots_by_canonical[key])
        for lot in pool:
            ident = (lot["upc"], lot["expiration_date"], lot["remaining"], lot["location"])
            if ident in seen:
                continue
            seen.add(ident)
            out.append(lot)
    return out


def _daily_rate(item, recent_sales, key):
    """Best available daily sales velocity from recent movement or 6-month totals."""
    recent = _float((recent_sales or {}).get(key))
    if recent > 0:
        return recent / 30.0, "30d", recent, None, None
    if item:
        for field, days, label in (("sales_30d", 30, "30d"),
                                   ("sales_3mo", 90, "3mo"),
                                   ("sales_6mo", 180, "6mo")):
            val = _float(item.get(field))
            if val > 0:
                return val / days, label, None, val if field == "sales_6mo" else None, val
    return 0.0, "none", 0.0, _float(item.get("sales_6mo")) if item else None, None


def score_sell_by_risk(products, copos_items, spoilage_rows, today: str | None = None,
                       window_days: int = 14, limit: int = 100,
                       recent_sales: dict | None = None, mapping=None) -> dict:
    """Pure risk scoring over already-loaded product/CoPOS/spoilage rows."""
    today_iso = _today(today)
    today_d = _parse_day(today_iso)
    window = max(1, int(window_days or 14))
    recent_sales = recent_sales or {}
    normalized_lots = _normalize_spoilage_rows(spoilage_rows)

    by_raw, by_canonical = _build_copos_matcher(copos_items or [])
    lots_by_raw: dict[str, list[dict]] = {}
    lots_by_canonical: dict[str, list[dict]] = {}
    for lot in normalized_lots:
        raw = _clean(lot.get("upc"))
        if not raw:
            continue
        lots_by_raw.setdefault(raw, []).append(lot)
        key = _canonical_key(raw)
        if key:
            lots_by_canonical.setdefault(key, []).append(lot)

    # Primary Barcode Inventory row per canonical key: prefer the stocked,
    # non-default aisle row (same rule as movement matching).
    primary: dict[str, dict] = {}
    for row in products or []:
        upc = _clean(row.get("upc"))
        if not upc:
            continue
        key = _canonical_key(upc)
        if not key:
            continue
        cand = primary.get(key)
        if cand is None:
            primary[key] = row
            continue
        def rank(r):
            qty = _float(r.get("qty", r.get("quantity_on_hand")))
            return (
                1 if qty > 0 else 0,
                1 if _clean(r.get("db_slug") or r.get("source_slug")).lower() != "default" else 0,
                1 if _clean(r.get("title") or r.get("description")) else 0,
                qty,
            )
        if rank(row) > rank(cand):
            primary[key] = row

    # Also include spoilage-only UPCs with active lots but no inventory row.
    pseudo_products = []
    for key, lots in lots_by_canonical.items():
        if key in primary:
            continue
        rem = sum(int(l.get("remaining") or 0) for l in lots)
        if rem <= 0:
            continue
        raw_upc = _clean(lots[0].get("upc"))
        pseudo_products.append({
            "upc": raw_upc, "title": "", "brand": "", "category": "",
            "source_db": "", "source_slug": "", "quantity_on_hand": rem,
            "shelf_stock": sum(int(l.get("remaining") or 0) for l in lots if l.get("location") == "shelf"),
            "back_stock": sum(int(l.get("remaining") or 0) for l in lots if l.get("location") != "shelf"),
        })

    def evaluate(product, spoilage_only=False):
        upc = _clean(product.get("upc"))
        if not upc:
            return None
        key = _canonical_key(upc)
        item, match_method = match_copos_item(upc, by_raw, by_canonical, mapping)
        if item is None and product.get("copos_match"):
            item, match_method = product.get("copos_match"), "provided"
        lots = _spoil_group_for(_candidate_keys(upc, mapping), lots_by_canonical, lots_by_raw)
        rem_total = sum(int(l.get("remaining") or 0) for l in lots)
        shelf_lots = sum(int(l.get("remaining") or 0) for l in lots if l.get("location") == "shelf")
        back_lots = rem_total - shelf_lots
        known_expiries = []
        for lot in lots:
            d = _parse_day(lot.get("expiration_date"))
            if d is not None and d.isoformat() != UNKNOWN_EXPIRY:
                known_expiries.append(d)
        earliest = min(known_expiries) if known_expiries else None
        days_left = (earliest - today_d).days if earliest is not None else None
        expired = bool(days_left is not None and days_left < 0 and rem_total > 0)

        on_hand = jsnum.trunc_int(product.get("qty", product.get("quantity_on_hand")))
        if spoilage_only:
            on_hand = rem_total
        shelf = jsnum.trunc_int(product.get("shelf_stock"))
        back = jsnum.trunc_int(product.get("back_stock"))
        if "shelf_stock" not in product and "back_stock" not in product:
            shelf, back = max(0, on_hand), 0
        elif shelf + back != on_hand and on_hand >= 0:
            back = min(max(0, back), on_hand)
            shelf = on_hand - back

        rate, basis, recent_30, sales_6mo, sales_any = _daily_rate(item, recent_sales, key)
        days_supply = (on_hand / rate) if rate > 0 else None
        if item:
            sales_30d = _float(item.get("sales_30d")) if item.get("sales_30d") is not None else recent_30 or 0.0
        else:
            sales_30d = recent_30 or 0.0
        if item is None and key in recent_sales:
            rate = _float(recent_sales[key]) / 30.0
            basis = "30d"
            days_supply = (on_hand / rate) if rate > 0 else None
        sales_3mo = _float(item.get("sales_3mo")) if item and item.get("sales_3mo") is not None else 0.0
        if item is None:
            sales_6mo = None
        elif item.get("sales_6mo") is not None:
            sales_6mo = _float(item.get("sales_6mo"))

        risk_units = 0
        if rem_total > 0 and days_left is not None:
            if days_left < 0:
                risk_units = rem_total
            else:
                projected = rate * max(0, days_left)
                risk_units = max(0.0, rem_total - projected)
        risk_units_i = jsnum.js_round(risk_units)

        risk, action, score = "low", "Monitor", 0
        if expired:
            risk = "critical"
            action = "Expired stock — remove/markdown and check the lot"
            score = 500 + rem_total * 10 + abs(days_left or 0) * 5
        elif days_left is not None and days_left <= window and rem_total > 0:
            if risk_units_i > 0 or rate <= 0:
                risk = "high"
                action = "Markdown / rotate now — stock may expire before it sells"
                score = 350 + risk_units_i * 10 + max(0, window - days_left) * 4
            else:
                risk = "medium"
                action = "Expiring soon — rotate and watch sell-through"
                score = 230 + rem_total * 2 + max(0, window - days_left) * 2
        elif on_hand > 0 and rate <= 0:
            # No recent sales and still on hand; only flag when stock exists.
            risk = "medium"
            action = "No recent sales — review overstock / consider markdown"
            score = 180 + on_hand
        elif days_supply is not None and days_supply >= 45 and on_hand > 0:
            risk = "medium" if days_supply >= 90 else "low"
            action = "Overstock vs sales velocity — reduce order"
            score = (210 if risk == "medium" else 60) + days_supply
        reorder_needed = bool(rate > 0 and on_hand <= 0)
        if reorder_needed:
            risk = "low" if risk == "low" else risk
            action = "Out of stock — reorder"
            score = max(score, 120 + rate * 5)

        # Skip ordinary healthy rows; keep risk rows and replenishment signals.
        if risk == "low" and not reorder_needed and on_hand >= 0 and not expired:
            return None
        description = _clean(product.get("title") or product.get("description") or
                             (item.get("description") if item else ""))
        brand = _clean(product.get("brand") or "")
        srp = nz.parse_number(product.get("srp") if product.get("srp") is not None else product.get("price"))
        cost = nz.parse_number(product.get("cost"))
        if srp is None and item:
            srp = nz.parse_number(item.get("unit_srp"))
        if cost is None and item:
            cost = nz.parse_number(item.get("unit_cost"))
        stock_value = jsnum.r2(max(0, on_hand) * (cost if cost is not None else (srp if srp is not None else 0)))
        return {
            "upc": upc,
            "copos_code": _clean(item.get("code")) if item else "",
            "description": description or (item.get("description") if item else ""),
            "brand": brand,
            "category": _clean(product.get("category") or ""),
            "db": _clean(product.get("source_db") or product.get("db_slug") or product.get("source_slug") or ""),
            "on_hand": on_hand,
            "shelf_stock": shelf,
            "back_stock": back,
            "spoilage_remaining": rem_total,
            "spoilage_shelf": shelf_lots,
            "spoilage_back": back_lots,
            "lot_count": len(lots),
            "earliest_expiry": earliest.isoformat() if earliest else "",
            "days_left": days_left,
            "expired": expired,
            "risk": risk,
            "action": action,
            "risk_score": score,
            "risk_units": risk_units_i,
            "sales_30d": jsnum.r2(sales_30d),
            "sales_3mo": jsnum.r2(sales_3mo) if sales_3mo else 0.0,
            "sales_6mo": jsnum.r2(sales_6mo) if sales_6mo is not None else None,
            "sales_basis": basis,
            "daily_rate": jsnum.js_round(rate, 3),
            "days_of_supply": jsnum.r1(days_supply) if days_supply is not None else None,
            "reorder_needed": reorder_needed,
            "unit_srp": srp,
            "unit_cost": cost,
            "stock_value": stock_value,
            "last_sold": _clean(item.get("date_last_sold")) if item else "",
            "match_method": match_method,
            "spoilage_only": spoilage_only,
        }

    rows = []
    for row in primary.values():
        res = evaluate(row)
        if res:
            rows.append(res)
    for pseudo in pseudo_products:
        res = evaluate(pseudo, spoilage_only=True)
        if res:
            rows.append(res)

    rows.sort(key=lambda r: (-r["risk_score"], r["days_left"] if r["days_left"] is not None else 99999,
                             r["description"].lower(), r["upc"]))
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for r in rows:
        counts[r["risk"]] = counts.get(r["risk"], 0) + 1
    at_risk_units = sum(r["risk_units"] for r in rows)
    at_risk_value = jsnum.r2(sum(r["stock_value"] for r in rows if r["risk"] in ("critical", "high")))
    summary = {
        "today": today_iso,
        "window_days": window,
        "items_evaluated": len(primary) + len(pseudo_products),
        "rows": len(rows),
        "returned": min(len(rows), max(0, int(limit or 100))),
        "risk_counts": counts,
        "expired_items": sum(1 for r in rows if r["expired"]),
        "expiring_items": sum(1 for r in rows if r["days_left"] is not None and 0 <= r["days_left"] <= window),
        "at_risk_units": at_risk_units,
        "stock_value_at_risk": at_risk_value,
        "reorder_items": sum(1 for r in rows if r["reorder_needed"]),
        "no_sales_stock_items": sum(1 for r in rows if r["sales_basis"] == "none" and r["on_hand"] > 0),
        "copos_items": len(copos_items or []),
        "spoilage_lots": len(normalized_lots),
    }
    return {"summary": summary, "rows": rows[:max(0, int(limit or 100))]}


def build_sell_by_risk(catalog: dict, copos_db_path: str, spoilage_path: str | None,
                       today: str | None = None, window_days: int = 14,
                       limit: int = 100, store=None, mapping=None) -> dict:
    """Load the three sources read-only and score sell-by risk."""
    copos_items = load_copos_items(copos_db_path)
    spoilage_rows = load_spoilage_rows(spoilage_path)
    recent = recent_sales_from_store(store, today=today) if store is not None else {}
    result = score_sell_by_risk(
        (catalog or {}).get("rows", []), copos_items, spoilage_rows,
        today=today, window_days=window_days, limit=limit, recent_sales=recent, mapping=mapping)
    result["summary"]["sources"] = {
        "copos_db": os.path.abspath(os.path.expanduser(str(copos_db_path))),
        "spoilage_db": os.path.abspath(os.path.expanduser(str(spoilage_path))) if spoilage_path else "",
        "recent_daily_sales": len(recent),
    }
    return result


def sell_by_risk_text(result: dict, max_rows: int = 40) -> str:
    s = result.get("summary") or {}
    lines = [
        "SELL-BY RISK / REPLENISHMENT (CoPOS velocity + Barcode Inventory stock + Spoilage lots)",
        f"Date: {s.get('today', '')} · expiry window {s.get('window_days', 14)} day(s) · "
        f"evaluated {s.get('items_evaluated', 0)} item(s)",
        f"Risk: critical {s.get('risk_counts', {}).get('critical', 0)} · "
        f"high {s.get('risk_counts', {}).get('high', 0)} · "
        f"medium {s.get('risk_counts', {}).get('medium', 0)} · "
        f"reorder {s.get('reorder_items', 0)} · at-risk units {s.get('at_risk_units', 0)} "
        f"(value ${s.get('stock_value_at_risk', 0):.2f})",
        "",
    ]
    rows = result.get("rows") or []
    if not rows:
        lines.append("No sell-by risks found.")
        return "\n".join(lines) + "\n"
    for r in rows[:max_rows]:
        exp = r.get("earliest_expiry") or "—"
        left = "expired" if r.get("expired") else (f"{r['days_left']}d" if r.get("days_left") is not None else "—")
        rate = r.get("daily_rate") or 0
        lines.append(
            f"  [{r.get('risk', '').upper():<8}] {r.get('upc', ''):<16} "
            f"{(r.get('description') or '')[:36]:<36} {r.get('db', '')[:12]:<12} "
            f"oh {r.get('on_hand', 0):>5} shelf/back {r.get('shelf_stock', 0)}/{r.get('back_stock', 0)} "
            f"lot {r.get('spoilage_remaining', 0)} exp {exp} ({left}) "
            f"rate {rate:g}/d supply {r.get('days_of_supply') if r.get('days_of_supply') is not None else '—'} "
            f"at-risk {r.get('risk_units', 0)} — {r.get('action', '')}"
        )
    if len(rows) > max_rows:
        lines.append(f"  … {len(rows) - max_rows} more")
    return "\n".join(lines) + "\n"
