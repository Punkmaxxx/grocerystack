"""Price sync / drift audit between Barcode Inventory and CoPOS.

Read-only comparison of local SRP/Cost + CoPOS item pricing/sale windows, plus
safe helpers to:

* pull CoPOS prices into local inventory (backed up via BackupLedger),
* build a CoPOS ``IPTMP###.TXT`` price-change file for local → CoPOS drift rows
  (and sale-window findings for review).

Mirrored by ``spoilage-tracker/web/public/co-pos/lib/price_sync.js``.
"""
from __future__ import annotations

import os
import sqlite3
import json
import re
from datetime import date, datetime, timezone

import copos_formats as fmt
import normalize as nz
import jsnum
import mapping_registry as mr
import translator as tr
import backups as bk

try:
    from . import sell_by as sb
except Exception:  # noqa: BLE001 - flat repo import
    import sell_by as sb


def _clean(v):
    return str("" if v is None else v).strip()


def _num(v):
    return nz.parse_number(v)


def _day(v):
    s = _clean(v)[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _today(today=None):
    d = _day(today)
    return d.isoformat() if d else datetime.now(timezone.utc).date().isoformat()


def _table_columns(conn, table):
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def load_copos_price_items(copos_db_path: str) -> list[dict]:
    """Read-only CoPOS item price/sale fields from items or copos_items."""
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
        out = []
        for raw in conn.execute(f"SELECT * FROM {table}").fetchall():
            d = dict(raw)
            code = _clean(d.get(code_col) or d.get("code") or d.get("item_code"))
            if not code:
                continue
            out.append({
                "code": code,
                "alt_code": _clean(d.get("alt_code")),
                "description": _clean(d.get("description")),
                "category_code": _clean(d.get("category_code")),
                "department": _clean(d.get("department")),
                "vendor_code": _clean(d.get("vendor_code")),
                "unit_srp": _num(d.get("unit_srp")),
                "unit_cost": _num(d.get("unit_cost")),
                "margin": _num(d.get("margin")),
                "sale_price": _num(d.get("sale_price")),
                "sale_starts": _clean(d.get("sale_starts"))[:10],
                "sale_ends": _clean(d.get("sale_ends"))[:10],
                "member_sale_price": _num(d.get("member_sale_price")),
                "member_sale_starts": _clean(d.get("member_sale_starts"))[:10],
                "member_sale_ends": _clean(d.get("member_sale_ends"))[:10],
                "active": _clean(d.get("active")),
                "expiry_days": _num(d.get("expiry_days")),
                "qty_on_hand": _num(d.get("qty_on_hand")),
                "sales_6mo": _num(d.get("sales_6mo")),
                "date_last_sold": _clean(d.get("date_last_sold"))[:10],
            })
        return out
    finally:
        conn.close()


def _primary_products(catalog: dict):
    """One Barcode Inventory row per canonical key (stocked, non-Default first)."""
    primary = {}
    for row in (catalog or {}).get("rows") or []:
        upc = _clean(row.get("upc"))
        key = nz.canonical_code(upc) if upc else ""
        if not key:
            continue
        prev = primary.get(key)
        if prev is None:
            primary[key] = row
            continue
        def rank(r):
            qty = nz.parse_number(r.get("qty", r.get("quantity_on_hand"))) or 0
            return (
                1 if qty > 0 else 0,
                1 if _clean(r.get("source_slug") or r.get("db_slug")).lower() != "default" else 0,
                1 if _clean(r.get("title") or r.get("description")) else 0,
                float(qty),
            )
        if rank(row) > rank(prev):
            primary[key] = row
    return primary


def _sale_state(item: dict, today: date):
    sale_price = item.get("sale_price")
    starts = _day(item.get("sale_starts"))
    ends = _day(item.get("sale_ends"))
    has_sale = bool(sale_price is not None and sale_price > 0)
    active = False
    expired = False
    upcoming = False
    if has_sale:
        if starts and starts > today:
            upcoming = True
        elif ends and ends < today:
            expired = True
        else:
            active = True
    msale = _num(item.get("member_sale_price"))
    mstarts = _day(item.get("member_sale_starts"))
    mends = _day(item.get("member_sale_ends"))
    mactive = bool(msale is not None and msale > 0 and (not mstarts or mstarts <= today)
                   and (not mends or mends >= today))
    return {
        "sale_price": sale_price,
        "sale_starts": item.get("sale_starts") or "",
        "sale_ends": item.get("sale_ends") or "",
        "sale_active": active,
        "sale_expired": expired,
        "sale_upcoming": upcoming,
        "member_sale_price": msale,
        "member_sale_active": mactive,
    }


def score_price_sync(catalog: dict, copos_items: list[dict], today: str | None = None,
                     tolerance: float = 0.005, limit: int = 250, mapping=None) -> dict:
    """Pure price-drift scoring over catalog rows and CoPOS item rows."""
    today_iso = _today(today)
    today_d = date.fromisoformat(today_iso)
    try:
        tol_raw = float(tolerance) if tolerance not in (None, "") else 0.005
    except (TypeError, ValueError):
        tol_raw = 0.005
    if tol_raw == 0:
        tol_raw = 0.005
    tol = max(0.0, tol_raw)
    primary = _primary_products(catalog)
    by_raw, by_canonical = sb._build_copos_matcher(copos_items or [])
    matched_copos_codes = set()
    rows = []
    matched = 0
    clean = 0
    local_only = 0
    local_only_rows = []
    for key, row in primary.items():
        upc = _clean(row.get("upc"))
        item, method = sb.match_copos_item(upc, by_raw, by_canonical, mapping)
        if item is None:
            local_only += 1
            local_only_rows.append({
                "upc": upc, "description": _clean(row.get("title") or row.get("description")),
                "db": _clean(row.get("source_db") or row.get("source_slug") or row.get("db_slug")),
            })
            continue
        matched += 1
        matched_copos_codes.add(_clean(item.get("code")))
        lsrp = _num(row.get("srp") if row.get("srp") is not None else row.get("price"))
        lcost = _num(row.get("cost"))
        csrp = _num(item.get("unit_srp"))
        ccost = _num(item.get("unit_cost"))
        srp_delta = (jsnum.r2(csrp - lsrp) if csrp is not None and lsrp is not None else None)
        cost_delta = (jsnum.r2(ccost - lcost) if ccost is not None and lcost is not None else None)
        issues = []
        if lsrp is not None and csrp is not None:
            if abs(csrp - lsrp) > tol:
                issues.append("srp_copos_higher" if csrp > lsrp else "srp_local_higher")
        elif lsrp is None and csrp is not None:
            issues.append("srp_missing_local")
        elif csrp is None and lsrp is not None:
            issues.append("srp_missing_copos")
        if lcost is not None and ccost is not None:
            if abs(ccost - lcost) > tol:
                issues.append("cost_copos_higher" if ccost > lcost else "cost_local_higher")
        elif lcost is None and ccost is not None:
            issues.append("cost_missing_local")
        elif ccost is None and lcost is not None:
            issues.append("cost_missing_copos")
        sale = _sale_state(item, today_d)
        sale_issue = ("sale_expired" if sale["sale_expired"] else
                      ("sale_active" if sale["sale_active"] else
                       ("sale_upcoming" if sale["sale_upcoming"] else "")))
        if not issues and not sale_issue:
            clean += 1
            continue
        action = ""
        if issues:
            if any(x.endswith("_missing_copos") or x.endswith("_higher") for x in issues):
                action = "Review: local and CoPOS prices differ (push IPTMP or pull CoPOS)"
            else:
                action = "Review: CoPOS prices missing or lower (pull from CoPOS or update CoPOS)"
        if sale_issue == "sale_expired":
            action = (action + "; " if action else "") + "Sale window expired — verify/clear CoPOS sale"
        elif sale_issue == "sale_active":
            action = (action + "; " if action else "") + "Sale active in CoPOS"
        elif sale_issue == "sale_upcoming":
            action = (action + "; " if action else "") + "Sale starts soon"
        rows.append({
            "upc": upc,
            "local_db": _clean(row.get("source_db") or row.get("source_slug") or row.get("db_slug")),
            "db_slug": _clean(row.get("source_slug") or row.get("db_slug")),
            "description": _clean(row.get("title") or row.get("description") or item.get("description")),
            "copos_code": _clean(item.get("code")),
            "match_method": method,
            "srp_local": lsrp,
            "srp_copos": csrp,
            "srp_delta": srp_delta,
            "cost_local": lcost,
            "cost_copos": ccost,
            "cost_delta": cost_delta,
            "margin_local": (jsnum.js_round((lsrp - lcost) / lsrp * 1000) / 10
                             if lsrp and lcost is not None and lsrp > 0 else None),
            "margin_copos": _num(item.get("margin")),
            "issues": issues,
            "drift": bool(issues),
            "sale": sale,
            "sale_issue": sale_issue,
            "action": action,
            "has_issue": bool(issues or sale_issue),
            "can_push_local": bool(
                (lsrp is not None or lcost is not None) and bool(issues)
            ),
            "can_pull_copos": bool(
                (csrp is not None or ccost is not None) and bool(issues)
            ),
        })
    copos_only = [item for item in (copos_items or [])
                  if _clean(item.get("code")) not in matched_copos_codes]
    rows.sort(key=lambda r: (0 if r["drift"] else 1, 0 if r["sale_issue"] == "sale_expired" else 1,
                             r["description"].lower(), r["upc"]))
    summary = {
        "today": today_iso,
        "tolerance": tol,
        "local_items": len(primary),
        "copos_items": len(copos_items or []),
        "matched": matched,
        "clean": clean,
        "mismatch_rows": sum(1 for r in rows if r["drift"]),
        "sale_issue_rows": sum(1 for r in rows if r["sale_issue"] in ("sale_expired", "sale_active", "sale_upcoming")),
        "sale_expired_rows": sum(1 for r in rows if r["sale_issue"] == "sale_expired"),
        "sale_active_rows": sum(1 for r in rows if r["sale_issue"] == "sale_active"),
        "srp_mismatch": sum(1 for r in rows if any(x.startswith("srp_") for x in r["issues"])),
        "cost_mismatch": sum(1 for r in rows if any(x.startswith("cost_") for x in r["issues"])),
        "missing_price_rows": sum(1 for r in rows if any("_missing_" in x for x in r["issues"])),
        "local_only": local_only,
        "copos_only": len(copos_only),
        "rows": len(rows),
        "returned": min(len(rows), max(0, int(limit or 250))),
    }
    return {"summary": summary, "rows": rows[:max(0, int(limit or 250))],
            "local_only": local_only_rows[:50],
            "copos_only": [{"code": _clean(c.get("code")), "description": _clean(c.get("description")),
                            "unit_srp": c.get("unit_srp"), "unit_cost": c.get("unit_cost"),
                            "sales_6mo": c.get("sales_6mo")} for c in copos_only[:50]]}


def build_price_sync(catalog: dict, copos_db_path: str, today: str | None = None,
                     tolerance: float = 0.005, limit: int = 250, mapping=None) -> dict:
    items = load_copos_price_items(copos_db_path)
    result = score_price_sync(catalog, items, today=today, tolerance=tolerance, limit=limit, mapping=mapping)
    result["summary"]["sources"] = {"copos_db": os.path.abspath(os.path.expanduser(str(copos_db_path)))}
    return result


def build_price_push_rows(result: dict, direction: str = "local_to_copos") -> list[dict]:
    """Rows for 8.1 Pricing File (IPTMP###.TXT) from price-sync mismatch rows."""
    out = []
    for r in result.get("rows") or []:
        if direction == "local_to_copos":
            if not r.get("can_push_local", False) or not r.get("drift"):
                continue
            srp, cost = r.get("srp_local"), r.get("cost_local")
            code = r.get("upc")
        else:
            if not r.get("can_pull_copos", False) or not r.get("drift"):
                continue
            srp, cost = r.get("srp_copos"), r.get("cost_copos")
            code = r.get("copos_code") or r.get("upc")
        if srp is None and cost is None:
            continue
        out.append({
            "code": code,
            "description": _clean(r.get("description")),
            "unit_cost": f"{cost:.2f}" if cost is not None else "",
            "unit_srp": f"{srp:.2f}" if srp is not None else "",
            "qty_case": "", "case_cost": "", "case_retail": "",
        })
    return out


def price_push_text(result: dict, direction: str = "local_to_copos") -> dict:
    rows = build_price_push_rows(result, direction=direction)
    return {
        "direction": direction, "rows": rows,
        "filename": "IPTMP001.TXT",
        "text": fmt.write_table_text(fmt.PRICING_COLUMNS, rows,
                                     preamble=fmt.pricing_preamble()),
        "summary": {"rows": len(rows), "direction": direction},
    }


def apply_price_sync_to_inventory(result: dict, barcode_dir: str,
                                  direction: str = "copos_to_inventory",
                                  fields=("srp", "cost"), store=None,
                                  actor: str = "CoPOS Bridge Price Sync", mapping=None) -> dict:
    """Pull CoPOS prices into local inventory rows (backed up first)."""
    if direction != "copos_to_inventory":
        raise ValueError("Only copos_to_inventory can update inventory; local_to_copos builds IPTMP files.")
    chosen = [f for f in (fields or ()) if f in ("srp", "cost")]
    if not chosen:
        raise ValueError("Choose at least one field to pull: srp and/or cost.")
    rows = [r for r in result.get("rows") or [] if r.get("can_pull_copos")]
    files = {}
    barcode_dir = os.path.abspath(barcode_dir)
    for row in rows:
        upc = _clean(row.get("upc"))
        if not upc:
            continue
        # local entry file is not in result rows; resolve via catalog rows by upc.
    # Read local catalog to resolve each row's database file and current values.
    catalog = tr.load_local_catalog(barcode_dir)
    by_upc = {}
    for r in catalog.get("rows") or []:
        if _clean(r.get("upc")):
            by_upc.setdefault(_clean(r.get("upc")), r)
    updates = []
    for row in rows:
        upc = _clean(row.get("upc"))
        local_row = by_upc.get(upc)
        if not local_row:
            continue
        db_file = _clean(local_row.get("source_file"))
        if db_file:
            files.setdefault(db_file, []).append((row, local_row))
    if not files:
        return {"updated": 0, "items": [], "backup_dir": "", "backup_id": None,
                "fields": chosen}
    ledger = bk.BackupLedger(barcode_dir)
    touched = list(files.keys())
    rec = ledger.create("apply-price-sync", barcode_dir, touched,
                        metadata={"direction": direction, "fields": list(chosen)},
                        summary={"updated": 0})
    backup = rec["backup_dir"]
    updated = 0
    items = []
    ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    try:
        for db_file, pairs in files.items():
            conn = sqlite3.connect(db_file)
            try:
                cols = _table_columns(conn, "products")
                if "products" not in {r[0] for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'")}:
                    # CoPOS items DB support
                    icols = _table_columns(conn, "items")
                    if "items" in {r[0] for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'")}:
                        for row, _local in pairs:
                            code = _clean(row.get("upc"))
                            sets, vals = [], []
                            if "srp" in chosen and row.get("srp_copos") is not None and "unit_srp" in icols:
                                sets.append("unit_srp=?"); vals.append(float(row["srp_copos"]))
                            if "cost" in chosen and row.get("cost_copos") is not None and "unit_cost" in icols:
                                sets.append("unit_cost=?"); vals.append(float(row["cost_copos"]))
                            if not sets:
                                continue
                            if "updated_at" in icols:
                                sets.append("updated_at=?"); vals.append(ts)
                            conn.execute(f"UPDATE items SET {', '.join(sets)} WHERE code=?", vals + [code])
                            updated += 1
                            items.append({"upc": code, "db": "copos", "fields": chosen,
                                          "srp": row.get("srp_copos"), "cost": row.get("cost_copos")})
                    continue
                sets_by_conn = []
                for row, local in pairs:
                    upc = _clean(row.get("upc"))
                    sets, vals = [], []
                    if "srp" in chosen and row.get("srp_copos") is not None:
                        if "srp" in cols:
                            sets.append("srp=?"); vals.append(float(row["srp_copos"]))
                        elif "lowest_price" in cols or "highest_price" in cols:
                            high = float(row["srp_copos"])
                            low = float(row.get("cost_copos") or row["srp_copos"])
                            if "lowest_price" in cols:
                                sets.append("lowest_price=?"); vals.append(low)
                            if "highest_price" in cols:
                                sets.append("highest_price=?"); vals.append(high)
                    if "cost" in chosen and row.get("cost_copos") is not None and "cost" in cols:
                        sets.append("cost=?"); vals.append(float(row["cost_copos"]))
                    if not sets:
                        continue
                    if "updated_at" in cols:
                        sets.append("updated_at=?"); vals.append(ts)
                    if "updated_by" in cols:
                        sets.append("updated_by=?"); vals.append(actor)
                    sets_by_conn.append((sets, vals, upc))
                    updated += 1
                    items.append({"upc": upc, "db": local.get("source_db"),
                                  "srp": row.get("srp_copos"), "cost": row.get("cost_copos"),
                                  "fields": chosen})
                for sets, vals, upc in sets_by_conn:
                    conn.execute(f"UPDATE products SET {', '.join(sets)} WHERE upc=?", vals + [upc])
                conn.commit()
            finally:
                conn.close()
    finally:
        ledger.finalize(rec["id"], summary={"updated": updated, "fields": list(chosen),
                                            "direction": direction}, status="applied")
    if mapping is not None:
        try:
            ref = (result.get("summary") or {}).get("today") or datetime.now().date().isoformat()
            for it in items:
                upc = _clean(it.get("upc"))
                if not upc or not isinstance(it.get("fields"), (list, tuple)):
                    continue
                for f in it.get("fields"):
                    if f in ("srp", "cost") and it.get(f) is not None:
                        mr.record_provenance(mapping, "product", upc, f, str(it[f]),
                                             "CoPOS price sync", ref, 1.0, actor)
            mapping.save()
        except Exception:
            pass
    if store is not None:
        try:
            store.audit("import", "apply-price-sync", direction,
                        json.dumps({"updated": updated, "fields": list(chosen)}))
        except Exception:
            pass
    return {"updated": updated, "items": items, "backup_dir": backup,
            "backup_id": rec["id"], "fields": chosen, "direction": direction}


def price_sync_text(result: dict, max_rows: int = 40) -> str:
    s = result.get("summary") or {}
    lines = [
        "PRICE SYNC / DRIFT AUDIT (Barcode Inventory ↔ CoPOS)",
        f"Date: {s.get('today', '')} · matched {s.get('matched', 0)} of {s.get('local_items', 0)} local items "
        f"· clean {s.get('clean', 0)} · mismatches {s.get('mismatch_rows', 0)} "
        f"(SRP {s.get('srp_mismatch', 0)}, cost {s.get('cost_mismatch', 0)}, missing {s.get('missing_price_rows', 0)}) "
        f"· sale windows expired {s.get('sale_expired_rows', 0)} / active {s.get('sale_active_rows', 0)}",
        f"Local-only {s.get('local_only', 0)} · CoPOS-only {s.get('copos_only', 0)}",
        "",
    ]
    rows = result.get("rows") or []
    if not rows:
        lines.append("No price drift or sale-window issues found.")
        return "\n".join(lines) + "\n"
    for r in rows[:max_rows]:
        ls = f"{r['srp_local']:.2f}" if r.get("srp_local") is not None else "—"
        cs = f"{r['srp_copos']:.2f}" if r.get("srp_copos") is not None else "—"
        lc = f"{r['cost_local']:.2f}" if r.get("cost_local") is not None else "—"
        cc = f"{r['cost_copos']:.2f}" if r.get("cost_copos") is not None else "—"
        sale = ""
        if r.get("sale_issue"):
            sale = f" [{r['sale_issue']} {r.get('sale', {}).get('sale_price') or ''}]"
        lines.append(
            f"  {r.get('upc', ''):<16} {r.get('description', '')[:34]:<34} "
            f"{r.get('local_db', '')[:12]:<12} SRP {ls}→{cs} Cost {lc}→{cc} "
            f"{','.join(r.get('issues') or [])}{sale} — {r.get('action', '')}")
    if len(rows) > max_rows:
        lines.append(f"  … {len(rows) - max_rows} more")
    return "\n".join(lines) + "\n"
