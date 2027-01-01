"""Daily Close: pull CoPOS simulator sales into the daily movement pipeline.

The store already imports CoPOS Option 3.21 files and applies them idempotently
through :mod:`daily_movement`.  Daily Close adds the direct path from the
clean-room CoPOS database (same sales headers/lines the simulator/register
writes) and reconciles CoPOS ``Qty Spoiled`` against Spoilage Tracker manual
throw-aways for the period.

Everything here is read-only until the existing
``daily_movement.apply_daily_movement`` is called (which creates a BackupLedger
snapshot first).
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

import normalize as nz
import jsnum

try:  # package import when used from bridge helper/tests
    from . import daily_movement as dm
except Exception:  # noqa: BLE001 - flat repo import
    import daily_movement as dm

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _clean(v):
    return str("" if v is None else v).strip()


def _num(v, default=0.0):
    n = nz.parse_number(v)
    return default if n is None else float(n)


def _date(value):
    s = _clean(value)[:10]
    if not ISO_DATE.match(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _today_iso():
    return datetime.now(timezone.utc).date().isoformat()


def default_copos_db_path() -> str:
    """Default local CoPOS simulator SQLite path (env override or sibling repo)."""
    for env in ("COPOS_SIM_DB", "COPOS_DB_PATH"):
        value = os.environ.get(env)
        if value:
            return os.path.abspath(os.path.expanduser(value))
    here = os.path.dirname(os.path.abspath(__file__))
    sibling = os.path.join(os.path.dirname(here), "copos-sim", "copos-sim.db")
    return sibling


def resolve_copos_db_path(explicit: str | None = None) -> str:
    path = os.path.abspath(os.path.expanduser(str(explicit or "")))
    if not explicit:
        path = default_copos_db_path()
    if not os.path.isfile(path):
        raise FileNotFoundError(f"CoPOS simulator database not found: {path}")
    return path


def _columns(conn, table):
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _money(v):
    n = nz.parse_number(v)
    if n is None:
        return ""
    return f"{n:.2f}"


def _fmt(v):
    n = nz.parse_number(v)
    if n is None:
        return ""
    if float(n).is_integer():
        return str(int(n))
    return f"{float(n):.4f}".rstrip("0").rstrip(".")


def build_daily_movement_from_copos_db(copos_db_path: str, date_from: str | None = None,
                                       date_to: str | None = None) -> dict:
    """Build an Option 3.21 Daily Sales (Movement) By Item report from CoPOS.

    Reads the clean-room simulator's ``sales_headers``/``sales_lines`` tables
    (or ``copos_sales_*``) and its item table.  Qty Sold is the net of sales
    minus returns for non-voided headers; Qty Spoiled is 0 because the
    simulator has no waste stream (the reconciliation screen flags manual
    Spoilage Tracker throw-aways vs this 0).
    """
    path = resolve_copos_db_path(copos_db_path)
    frm = _date(date_from) or _date(date_to) or datetime.now().date() - timedelta(days=1)
    to = _date(date_to) or frm
    if frm > to:
        raise ValueError("Daily Close From Date is after Thru Date.")
    conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        items_table = "items" if _columns(conn, "items") else (
            "copos_items" if _columns(conn, "copos_items") else "")
        hdr_table = "sales_headers" if _columns(conn, "sales_headers") else (
            "copos_sales_headers" if _columns(conn, "copos_sales_headers") else "")
        lin_table = "sales_lines" if _columns(conn, "sales_lines") else (
            "copos_sales_lines" if _columns(conn, "copos_sales_lines") else "")
        if not items_table:
            raise ValueError("CoPOS database has no items table.")
        if not hdr_table or not lin_table:
            raise ValueError("CoPOS database has no sales_headers/sales_lines tables "
                             "(ring a sale or import a sales file first, or use a 3.21 report file).")
        hcols = _columns(conn, hdr_table)
        has_void = "void_flag" in hcols
        void_sql = " AND COALESCE(h.void_flag,'') NOT IN ('Y','V')" if has_void else ""
        stats_rows = conn.execute(
            f"""SELECT l.item_code,
                       COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS qty,
                       COALESCE(MAX(l.sale_date), '') AS last_date
                  FROM {lin_table} l
                  JOIN {hdr_table} h
                    ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
                   AND h.txn_no=l.txn_no AND h.register_no=l.register_no
                 WHERE l.sale_date >= ? AND l.sale_date <= ?{void_sql}
                 GROUP BY l.item_code""", (frm.isoformat(), to.isoformat())).fetchall()
        stats = {_clean(r["item_code"]): r for r in stats_rows}
        icols = _columns(conn, items_table)
        code_col = "code" if "code" in icols else "item_code"
        items = {}
        for raw in conn.execute(f"SELECT * FROM {items_table}").fetchall():
            d = dict(raw)
            code = _clean(d.get(code_col) or d.get("code") or d.get("item_code"))
            if code:
                items[code] = d
    finally:
        conn.close()

    rows = []
    total_qty = 0.0
    total_sales = 0.0
    total_cogs = 0.0
    for code in sorted(set(stats) | set(items)):
        st = stats.get(code)
        qty = float(st["qty"] or 0) if st else 0.0
        if abs(qty) < 1e-9 or code not in items:
            continue
        item = items[code]
        cost = _num(item.get("unit_cost"))
        srp = _num(item.get("unit_srp"))
        revenue = qty * srp
        cogs = qty * cost
        gp = revenue - cogs
        achieved = (gp / revenue * 100) if revenue else 0.0
        applied = nz.parse_number(item.get("margin"))
        if applied is None and srp:
            applied = (srp - cost) / srp * 100
        row = {
            "code": code,
            "description": _clean(item.get("description")),
            "brand": _clean(item.get("brand_code")),
            "pack_size": _clean(item.get("pack_size")),
            "vendor_code": _clean(item.get("vendor_code")),
            "vendor_sku": _clean(item.get("vendor_sku")),
            "category_code": _clean(item.get("category_code")),
            "department": _clean(item.get("department")),
            "item_location": _clean(item.get("location")),
            "current_unit_srp": _money(item.get("unit_srp")),
            "current_unit_cost": _money(item.get("unit_cost")),
            "applied_margin": _fmt(applied),
            "avg_srp": _money(srp),
            "avg_cost": _money(cost),
            "qty_sold": _fmt(qty),
            "qty_sold_on_sale": "",
            "total_srp": f"{revenue:.2f}",
            "total_cogs": f"{cogs:.2f}",
            "gross_profit": f"{gp:.2f}",
            "gross_profit_regular": f"{gp:.2f}",
            "gross_profit_on_sale": "0.00",
            "achieved_margin": f"{achieved:.1f}",
            "member_avg_srp": "", "member_qty_sold": "", "member_total_srp": "",
            "member_total_cogs": "", "member_gross_profit": "", "member_achieved_margin": "",
            "non_member_avg_srp": "", "non_member_qty_sold": "", "non_member_total_srp": "",
            "non_member_total_cogs": "", "non_member_gross_profit": "",
            "non_member_achieved_margin": "",
            "last_sold_on": nz.format_date_us((st["last_date"] if st else "") or ""),
            "gen_sale_price": _money(item.get("sale_price")),
            "gen_sale_starts": nz.format_date_us(item.get("sale_starts") or ""),
            "gen_sale_ends": nz.format_date_us(item.get("sale_ends") or ""),
            "mo_sale_price": _money(item.get("member_sale_price")),
            "mo_sale_starts": nz.format_date_us(item.get("member_sale_starts") or ""),
            "mo_sale_ends": nz.format_date_us(item.get("member_sale_ends") or ""),
            "qty_low": _fmt(item.get("reorder_level")),
            "qty_spoiled": "0",
            "qty_case": _fmt(item.get("qty_case")),
        }
        rows.append(row)
        total_qty += qty
        total_sales += revenue
        total_cogs += cogs

    source_file = f"{os.path.basename(path)}:{frm.isoformat()}..{to.isoformat()}"
    metadata = {
        "from_date": frm.isoformat(), "to_date": to.isoformat(),
        "source": "copos-db", "source_file": source_file,
        "created_on": nz.format_date_us(datetime.now().date().isoformat()),
        "sorted_by": "Item Code", "use_units": "Units",
        "summary": {"qty_sold": jsnum.js_round(total_qty, 4), "qty_spoiled": 0.0,
                    "items": len(rows), "rows": len(rows),
                    "sales": jsnum.r2(total_sales), "cogs": jsnum.r2(total_cogs)},
    }
    totals = {"qty_sold": jsnum.js_round(total_qty, 4), "qty_spoiled": 0.0,
              "sales": jsnum.r2(total_sales), "cogs": jsnum.r2(total_cogs),
              "rows": len(rows)}
    return {"rows": rows, "metadata": metadata, "totals": totals,
            "from_date": frm.isoformat(), "to_date": to.isoformat(),
            "source": "copos-db", "source_file": source_file}


def stage_daily_close_from_copos_db(store, copos_db_path: str,
                                    date_from: str | None = None,
                                    date_to: str | None = None) -> dict:
    """Build and stage a CoPOS Daily Close report into the staging store."""
    built = build_daily_movement_from_copos_db(copos_db_path, date_from, date_to)
    res = store.upsert_daily_movement(
        built["rows"], built["metadata"], built["totals"],
        source_file=built["source_file"])
    rows = built["rows"]
    return {
        **res,
        "source": "copos-db",
        "parsed": len(rows),
        "qty_sold": jsnum.js_round(sum(_num(r.get("qty_sold")) for r in rows), 4),
        "qty_spoiled": jsnum.js_round(sum(_num(r.get("qty_spoiled")) for r in rows), 4),
        "from_date": built["from_date"], "to_date": built["to_date"],
        "summary": built["metadata"].get("summary") or {},
        "totals": built["totals"],
        "top_products": dm.top_daily_products_from_parsed(rows, 10),
    }


def spoilage_reconciliation(preview_or_rows, spoilage_path: str | None) -> dict:
    """Compare CoPOS Qty Spoiled with Spoilage Tracker manual throw-aways.

    Manual throw-aways are the ``thrown_away`` amounts on normal stock lots
    whose update date falls in the report period; daily movement's own
    informational ``entry_mode='spoilage'`` markers are excluded so repeated
    previews/apply stay stable.
    """
    if isinstance(preview_or_rows, dict):
        period_start = _clean(preview_or_rows.get("period_start"))
        period_end = _clean(preview_or_rows.get("period_end"))
        entries = preview_or_rows.get("entries") or []
        # Use the raw staged report rows when available for exact decimal
        # Qty Spoiled; preview entries carry rounded spoiled_units too.
        raw_rows = None
        store = preview_or_rows.get("_store")
        if store is not None:
            try:
                raw_rows = store.daily_movement_rows(period_end)
            except Exception:
                raw_rows = None
        if raw_rows:
            copos: dict[str, dict] = {}
            for r in raw_rows:
                d = dict(r)
                code = _clean(d.get("item_code") or d.get("code"))
                if not code:
                    continue
                key = dm._canonical(code)
                spoil = _num(d.get("qty_spoiled"))
                if spoil <= 0:
                    continue
                rec = copos.setdefault(key, {"code": code, "description": _clean(d.get("description")),
                                             "copos_spoiled": 0.0, "spoiled_units": 0})
                rec["copos_spoiled"] += spoil
                rec["spoiled_units"] += dm.round_units(spoil)
        else:
            copos: dict[str, dict] = {}
            for e in entries:
                code = _clean(e.get("code") or e.get("item_code"))
                if not code:
                    continue
                key = dm._canonical(code)
                units = int(e.get("spoiled_units") or dm.round_units(e.get("qty_spoiled")))
                if units <= 0 and _num(e.get("qty_spoiled")) <= 0:
                    continue
                rec = copos.setdefault(key, {"code": code, "description": _clean(e.get("description")),
                                             "copos_spoiled": 0.0, "spoiled_units": 0})
                rec["spoiled_units"] += units
                rec["copos_spoiled"] += _num(e.get("qty_spoiled"), float(units))
    else:
        period_start = ""
        period_end = ""
        entries = list(preview_or_rows or [])
        copos = {}
        for e in entries:
            code = _clean(e.get("code") or e.get("item_code"))
            if not code:
                continue
            key = dm._canonical(code)
            units = int(e.get("spoiled_units") or dm.round_units(e.get("qty_spoiled")))
            if units <= 0 and _num(e.get("qty_spoiled")) <= 0:
                continue
            rec = copos.setdefault(key, {"code": code, "description": _clean(e.get("description")),
                                         "copos_spoiled": 0.0, "spoiled_units": 0})
            rec["spoiled_units"] += units
            rec["copos_spoiled"] += _num(e.get("qty_spoiled"), float(units))

    st_rows: dict[str, dict] = {}
    available = bool(spoilage_path and os.path.isfile(str(spoilage_path)))
    if available and period_start and period_end:
        try:
            conn = sqlite3.connect("file:" + os.path.abspath(str(spoilage_path)) + "?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error:
            available = False
        if available:
            try:
                cols = _columns(conn, "expirations")
                if {"upc", "thrown_away"} <= cols:
                    time_col = "updated_at" if "updated_at" in cols else (
                        "recorded_at" if "recorded_at" in cols else "")
                    where = ["COALESCE(thrown_away, 0) > 0"]
                    if "entry_mode" in cols:
                        where.append("LOWER(COALESCE(entry_mode, 'delivery')) != 'spoilage'")
                    if "deleted" in cols:
                        where.append("COALESCE(deleted, 0) = 0")
                    if time_col:
                        where.append(f"substr(COALESCE({time_col}, ''), 1, 10) >= ?")
                        where.append(f"substr(COALESCE({time_col}, ''), 1, 10) <= ?")
                        rows = conn.execute(
                            f"SELECT * FROM expirations WHERE {' AND '.join(where)}",
                            (period_start, period_end)).fetchall()
                    else:
                        rows = conn.execute(
                            f"SELECT * FROM expirations WHERE {' AND '.join(where)}").fetchall()
                    for raw in rows:
                        d = dict(raw)
                        upc = _clean(d.get("upc"))
                        if not upc:
                            continue
                        key = dm._canonical(upc)
                        rec = st_rows.setdefault(key, {"upc": upc, "st_spoiled": 0,
                                                       "description": "", "lots": 0})
                        rec["st_spoiled"] += jsnum.trunc_int(_num(d.get("thrown_away")))
                        rec["lots"] += 1
                        if not rec["description"]:
                            rec["description"] = _clean(d.get("note"))
            except sqlite3.Error:
                available = False
            finally:
                conn.close()

    out_rows = []
    for key in sorted(set(copos) | set(st_rows)):
        c = copos.get(key) or {}
        s = st_rows.get(key) or {}
        cspo = float(c.get("copos_spoiled") or c.get("spoiled_units") or 0)
        spo = int(s.get("st_spoiled") or 0)
        cspo_display = int(c.get("spoiled_units") or dm.round_units(cspo))
        diff = cspo_display - spo
        if diff == 0:
            status = "matched"
        elif diff > 0:
            status = "copos_higher"
        else:
            status = "spoilage_tracker_higher"
        out_rows.append({
            "canonical_key": key,
            "code": _clean(c.get("code") or s.get("upc")),
            "description": _clean(c.get("description") or s.get("description")),
            "copos_spoiled": cspo,
            "copos_units": cspo_display,
            "spoilage_tracker_spoiled": spo,
            "difference": diff,
            "status": status,
            "lot_count": int(s.get("lots") or 0),
        })
    matched = sum(1 for r in out_rows if r["status"] == "matched")
    copos_higher = sum(1 for r in out_rows if r["status"] == "copos_higher")
    st_higher = sum(1 for r in out_rows if r["status"] == "spoilage_tracker_higher")
    return {
        "available": available,
        "period_start": period_start, "period_end": period_end,
        "rows": out_rows,
        "summary": {
            "items": len(out_rows),
            "matched": matched,
            "copos_higher": copos_higher,
            "spoilage_tracker_higher": st_higher,
            "copos_units": sum(r["copos_units"] for r in out_rows),
            "spoilage_tracker_units": sum(r["spoilage_tracker_spoiled"] for r in out_rows),
            "difference_units": sum(r["difference"] for r in out_rows),
            "needs_review": copos_higher + st_higher,
            "spoilage_available": available,
        },
    }


def reconciliation_text(rec: dict, max_rows: int = 15) -> str:
    s = (rec or {}).get("summary") or {}
    if not rec:
        return ""
    lines = [
        f"Qty Spoiled reconciliation · {rec.get('period_start', '')} → {rec.get('period_end', '')}",
        f"  CoPOS units {s.get('copos_units', 0)} · Spoilage Tracker manual throw-aways "
        f"{s.get('spoilage_tracker_units', 0)} · matched {s.get('matched', 0)} · "
        f"CoPOS higher {s.get('copos_higher', 0)} · ST higher {s.get('spoilage_tracker_higher', 0)}"
        + ("" if rec.get("available") else " · Spoilage Tracker DB unavailable"),
    ]
    for r in (rec.get("rows") or [])[:max_rows]:
        if r.get("status") == "matched":
            continue
        lines.append(f"  [{r.get('status')}] {r.get('code')} {r.get('description', '')[:32]} "
                     f"CoPOS {r.get('copos_units', 0)} vs ST {r.get('spoilage_tracker_spoiled', 0)} "
                     f"(diff {r.get('difference'):+d})")
    if len([r for r in (rec.get("rows") or []) if r.get("status") != "matched"]) > max_rows:
        lines.append("  … more differences")
    return "\n".join(lines) + "\n"


def attach_reconciliation(preview: dict, spoilage_path: str | None, store=None) -> dict:
    """Attach spoil reconciliation to a daily movement preview in-place."""
    if store is not None:
        preview["_store"] = store
    preview["spoilage_reconciliation"] = spoilage_reconciliation(preview, spoilage_path)
    preview.pop("_store", None)
    preview["spoilage_reconciliation"] = preview["spoilage_reconciliation"]
    return preview


def build_daily_close_preview(store, catalog: dict, copos_db_path: str,
                              period_start: str | None = None,
                              period_end: str | None = None,
                              db_slugs=None,
                              spoilage_path: str | None = None,
                              add_new_default: bool = True,
                              catalog_all: dict | None = None) -> dict:
    """Stage the CoPOS simulator period and return a daily-movement preview."""
    staged = stage_daily_close_from_copos_db(store, copos_db_path, period_start, period_end)
    if period_end and _date(period_end):
        preview = dm.build_daily_movement_preview(
            store, catalog, db_slugs=db_slugs, period_end=period_end,
            spoilage_path=spoilage_path, add_new_default=add_new_default,
            catalog_all=catalog_all or catalog)
    else:
        preview = dm.build_daily_movement_preview(
            store, catalog, db_slugs=db_slugs, spoilage_path=spoilage_path,
            add_new_default=add_new_default, catalog_all=catalog_all or catalog)
    preview["source"] = "copos-db"
    preview["daily_close"] = True
    preview["staged"] = {k: staged.get(k) for k in (
        "rows", "parsed", "from_date", "to_date", "source_file", "qty_sold", "qty_spoiled")}
    preview = attach_reconciliation(preview, spoilage_path, store)
    preview["spoilage_reconciliation"]["source"] = "copos-db"
    return preview


def apply_daily_close(preview: dict, store, barcode_dir: str,
                      spoilage_path: str | None = None,
                      actor: str = "CoPOS Bridge Daily Close") -> dict:
    """Apply a daily-close preview through the existing backed-up apply path."""
    res = dm.apply_daily_movement(
        preview, store, barcode_dir, spoilage_path=spoilage_path,
        source_files=[preview.get("source_file") or "copos-db"], actor=actor)
    res["daily_close"] = True
    res["source"] = preview.get("source") or "copos-db"
    if preview.get("spoilage_reconciliation"):
        res["spoilage_reconciliation"] = preview["spoilage_reconciliation"]
    return res


def daily_close_history(store, limit: int = 12) -> list[dict]:
    """Recent staged daily movement / close reports with applied row counts."""
    out = []
    for rep in store.daily_movement_reports()[:max(1, int(limit or 12))]:
        item = dict(rep)
        try:
            applied = store.applied_daily_movement(item.get("period_start", ""),
                                                   item.get("period_end", ""))
            item["applied_rows"] = len(applied or {})
        except Exception:
            item["applied_rows"] = 0
        out.append(item)
    return out
