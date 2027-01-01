"""Count reconciliation: CoPOS counts ↔ Barcode Inventory ↔ Spoilage lots.

Extends the existing staged-count comparison with:

* Spoilage Tracker shelf/back/total lots per matched item and a spoilage
  mismatch flag (stock parity),
* explicit variance directions and reason requirements before apply,
* a CoPOS ``INYYYYMM.TXT`` export built from the local inventory,
* read-only pull/stage of the clean-room CoPOS simulator ``counts`` table,
* apply through the existing backed-up ``translator.apply_counts`` path plus
  date-preserving Spoilage Tracker lot reconciliation.

No databases are written until ``apply_count_reconciliation`` is called.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime

import copos_formats as fmt
import daily_movement as dm
import normalize as nz
import jsnum
import mapping_registry as mr
import translator as tr

try:
    from . import sell_by as sb
except Exception:  # noqa: BLE001 - flat repo import
    import sell_by as sb

VARIANCE_REASONS = [
    {"code": "spoilage_waste", "label": "Spoilage / waste",
     "hint": "Product expired, damaged, or was thrown away; check Spoilage Tracker throw-aways."},
    {"code": "unrecorded_sales", "label": "Unrecorded sales / returns",
     "hint": "CoPOS sales/returns not yet applied to inventory (run Daily Close)."},
    {"code": "receiving", "label": "Receiving / delivery error",
     "hint": "Delivery checked in late, mis-scanned, or entered under another aisle."},
    {"code": "theft_shrink", "label": "Theft / unknown shrink",
     "hint": "Unexplained loss not attributed to spoilage or sales."},
    {"code": "count_error", "label": "Count error / recount needed",
     "hint": "Recount the shelf/backstock before trusting the variance."},
    {"code": "other", "label": "Other (note)",
     "hint": "Other documented reason."},
]
REASON_CODES = {r["code"] for r in VARIANCE_REASONS}
REASON_LABELS = {r["code"]: r["label"] for r in VARIANCE_REASONS}


def _clean(v):
    return str("" if v is None else v).strip()


def _num(v, default=0.0):
    n = nz.parse_number(v)
    return default if n is None else float(n)


def _today_month():
    return datetime.now().strftime("%Y%m")


def _table_columns(conn, table):
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _date_iso(v):
    return _clean(v)[:10]


def _candidate_keys(code, mapping=None):
    raw = _clean(code).replace("'", "")
    if not raw:
        return []
    keys = []
    for c in tr._lookup_code_candidates(raw):
        if c and c not in keys:
            keys.append(c)
    canon = nz.canonical_code(raw)
    if canon and canon not in keys:
        keys.append(canon)
    for c in nz.plu_crosscheck_plu_keys(raw):
        if c not in keys:
            keys.append(c)
    for c in mr.alias_candidates(raw, mapping):
        if c and c not in keys:
            keys.append(c)
        k = nz.canonical_code(c)
        if k and k not in keys:
            keys.append(k)
    return keys


def _spoilage_rows(spoilage_path, spoilage_rows=None):
    if spoilage_rows is not None:
        return list(spoilage_rows)
    return sb.load_spoilage_rows(spoilage_path) if spoilage_path else []


def _spoilage_for(code, upc, lookup, mapping=None):
    seen = set()
    lots = []
    for raw in (code, upc):
        for cand in _candidate_keys(raw, mapping):
            for lot in lookup.get(cand, []) + lookup.get(nz.canonical_code(cand), []):
                ident = (lot.get("upc"), lot.get("expiration_date"), lot.get("remaining"),
                         lot.get("location"))
                if ident in seen:
                    continue
                seen.add(ident)
                lots.append(lot)
    shelf = sum(int(l.get("remaining") or 0) for l in lots if l.get("location") == "shelf")
    back = sum(int(l.get("remaining") or 0) for l in lots if l.get("location") != "shelf")
    return lots, shelf, back


def load_copos_counts(copos_db_path: str, month: str | None = None) -> dict:
    """Read the simulator's periodic count table (counts / copos_counts), read-only."""
    path = os.path.abspath(os.path.expanduser(str(copos_db_path or "")))
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"CoPOS simulator database not found: {copos_db_path}")
    conn = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        table = "counts" if _table_columns(conn, "counts") else (
            "copos_counts" if _table_columns(conn, "copos_counts") else "")
        if not table:
            return {"month": _clean(month) or "", "rows": [], "months": [], "available": False}
        cols = _table_columns(conn, table)
        code_col = "code" if "code" in cols else "item_code"
        qty_col = "qty" if "qty" in cols else ("quantity" if "quantity" in cols else "")
        months = [r[0] for r in conn.execute(
            f"SELECT DISTINCT count_month FROM {table} ORDER BY count_month DESC").fetchall()
            if r[0]]
        chosen = _clean(month) or (months[0] if months else "")
        if chosen:
            rows = conn.execute(
                f"SELECT * FROM {table} WHERE count_month=? ORDER BY {code_col}", (chosen,)).fetchall()
        else:
            rows = []
        out = []
        for raw in rows:
            d = dict(raw)
            code = _clean(d.get(code_col) or d.get("code"))
            if not code:
                continue
            out.append({
                "code": code,
                "quantity": _num(d.get(qty_col), 0) if qty_col else _num(d.get("quantity")),
                "description": _clean(d.get("description")),
                "count_month": _clean(d.get("count_month")) or chosen,
                "location": _clean(d.get("location")),
                "category": _clean(d.get("category")),
                "department": _clean(d.get("department")),
                "break_pack": _clean(d.get("break_pack")),
                "brand": _clean(d.get("brand")),
            })
        return {"month": chosen, "rows": out, "months": months, "available": True,
                "source": "copos-db"}
    finally:
        conn.close()


def stage_counts_from_copos_db(store, copos_db_path: str, month: str | None = None) -> dict:
    """Stage the simulator's latest/selected periodic counts into the bridge store."""
    loaded = load_copos_counts(copos_db_path, month=month)
    if not loaded["rows"]:
        raise ValueError("No counts found in the CoPOS simulator database "
                         "(enter periodic counts in the simulator or import INYYYYMM.TXT).")
    res = store.upsert_counts(loaded["rows"], count_month=loaded["month"],
                              source_file=f"copos-db:{loaded['month']}")
    return {"parsed": len(loaded["rows"]), "count_month": loaded["month"],
            "source": "copos-db", "totals": res, "rows": loaded["rows"]}


def build_count_export(catalog: dict, db_slugs=None, month: str | None = None) -> dict:
    """Build a CoPOS INYYYYMM.TXT inventory count file from local inventory."""
    month = _clean(month) or _today_month()
    if db_slugs:
        catalog = tr.filter_catalog(catalog, db_slugs)
    kept, duplicates = tr.dedupe_catalog(catalog.get("rows") or [])
    rows = []
    total_units = 0
    for r in kept:
        upc = _clean(r.get("upc"))
        if not upc:
            continue
        qty = max(0, jsnum.js_round(_num(r.get("quantity_on_hand", r.get("qty")))))
        total_units += qty
        rows.append({
            "code": upc,
            "quantity": qty,
            "break_pack": "",
            "description": _clean(r.get("title") or r.get("description")),
            "brand": _clean(r.get("brand")),
            "location": _clean(r.get("source_db") or r.get("source_slug")),
            "department": "",
            "category": _clean(r.get("category")),
        })
    rows.sort(key=lambda x: x["code"])
    text = fmt.write_table_text(fmt.COUNT_COLUMNS, rows, preamble=[])
    return {
        "month": month, "filename": f"IN{month}.TXT", "rows": rows, "text": text,
        "summary": {"rows": len(rows), "units": total_units,
                    "duplicates_merged": len(duplicates),
                    "databases": len(catalog.get("databases") or [])},
    }


def build_count_reconciliation(comparison: dict, catalog: dict | None = None,
                               spoilage_path: str | None = None,
                               reason_map: dict | None = None,
                               spoilage_rows=None, mapping=None) -> dict:
    """Enhance ``compare_counts`` output with ST parity and reason tracking."""
    catalog = catalog or {"rows": []}
    lot_rows = _spoilage_rows(spoilage_path, spoilage_rows)
    lookup: dict[str, list[dict]] = {}
    for lot in lot_rows:
        upc = _clean(lot.get("upc"))
        if not upc:
            continue
        for key in _candidate_keys(upc, mapping):
            lookup.setdefault(key, []).append(lot)
    local_by_upc = {}
    for row in catalog.get("rows") or []:
        upc = _clean(row.get("upc"))
        if upc:
            local_by_upc.setdefault(upc, row)
    reason_map = reason_map or {}

    def reason_for(*codes):
        for key in codes:
            raw = _clean(key)
            if not raw:
                continue
            for candidate in (raw, nz.canonical_code(raw)):
                if candidate in reason_map and reason_map[candidate]:
                    return _clean(reason_map[candidate])
        return ""

    entries = []
    totals = {"total": len(comparison.get("entries") or []), "matched": 0,
              "not_found": 0, "variance_rows": 0, "variance_short": 0,
              "variance_over": 0, "matched_clean": 0, "spoilage_matches": 0,
              "spoilage_mismatches": 0, "missing_reason": 0, "local_qty": 0,
              "counted_qty": 0, "variance_units": 0, "net_variance": 0}
    for raw in comparison.get("entries") or []:
        e = dict(raw)
        code = _clean(e.get("item_code") or e.get("code"))
        local = e.get("local") or {}
        if e.get("status") in ("match", "variance"):
            totals["matched"] += 1
            upc = _clean(local.get("upc"))
            local_row = local_by_upc.get(upc) or {}
            local_qty = _num(e.get("local_qty"))
            counted = _num(e.get("copos_qty", e.get("counted_qty")))
            delta = _num(e.get("delta"), counted - local_qty)
            lots, st_shelf, st_back = _spoilage_for(code, upc, lookup, mapping)
            st_total = st_shelf + st_back
            tracked = bool(lots)
            st_delta = (st_total - local_qty) if tracked else None
            st_mismatch = bool(tracked and st_delta != 0)
            reason = reason_for(code, upc, e.get("canonical_key"))
            reason_required = delta != 0
            e.update({
                "code": code,
                "status": "match" if delta == 0 else "variance",
                "current_qty": local_qty,
                "counted_qty": counted,
                "variance": jsnum.r2(delta),
                "variance_direction": "short" if delta < 0 else ("over" if delta > 0 else "none"),
                "current_shelf": (jsnum.trunc_int(_num(local_row.get("shelf_stock"))) if local_row and local_row.get("shelf_stock") is not None else max(0, jsnum.trunc_int(local_qty))),
                "current_back": jsnum.trunc_int(_num(local_row.get("back_stock"))) if local_row else 0,
                "spoilage_tracked": tracked,
                "spoilage_shelf": st_shelf,
                "spoilage_back": st_back,
                "spoilage_total": st_total,
                "spoilage_delta": st_delta,
                "spoilage_mismatch": st_mismatch,
                "reason": reason,
                "reason_label": REASON_LABELS.get(reason, reason),
                "reason_required": reason_required,
                "suggested_reasons": (
                    ["spoilage_waste", "theft_shrink", "count_error"] if delta < 0
                    else (["receiving", "unrecorded_sales", "count_error"] if delta > 0 else [])
                ),
            })
            totals["local_qty"] += local_qty
            totals["counted_qty"] += counted
            if delta:
                totals["variance_rows"] += 1
                totals["variance_units"] += abs(jsnum.js_round(delta))
                totals["net_variance"] += delta
                totals["variance_short" if delta < 0 else "variance_over"] += 1
                if not reason:
                    totals["missing_reason"] += 1
            else:
                totals["matched_clean"] += 1
            if tracked:
                if st_mismatch:
                    totals["spoilage_mismatches"] += 1
                else:
                    totals["spoilage_matches"] += 1
        else:
            totals["not_found"] += 1
            e.update({
                "code": code, "local_qty": None, "current_qty": None,
                "counted_qty": _num(e.get("copos_qty", e.get("counted_qty"))),
                "variance": None, "variance_direction": "unknown",
                "spoilage_tracked": False, "spoilage_shelf": 0, "spoilage_back": 0,
                "spoilage_total": 0, "spoilage_delta": None,
                "spoilage_mismatch": False,
                "reason": reason_for(code), "reason_label": "",
                "reason_required": False, "suggested_reasons": ["count_error"],
            })
            totals["counted_qty"] += _num(e.get("counted_qty"))
        entries.append(e)
    totals["ready_to_apply"] = totals["missing_reason"] == 0
    return {
        "count_month": comparison.get("count_month", ""),
        "entries": entries,
        "totals": undated_totals(totals),
        "summary": {
            **totals,
            "spoilage_available": bool(spoilage_path and os.path.isfile(str(spoilage_path))) or spoilage_rows is not None,
        },
        "reasons": VARIANCE_REASONS,
    }


def undated_totals(totals):
    return dict(totals)


def reconcile_counts(store, catalog: dict, spoilage_path: str | None = None,
                     count_month: str | None = None, db_slugs=None,
                     reason_map: dict | None = None, mapping=None) -> dict:
    comparison = tr.compare_counts(store, catalog, mapping=mapping,
                                   count_month=count_month, db_slugs=db_slugs)
    return build_count_reconciliation(comparison, catalog=catalog,
                                      spoilage_path=spoilage_path, reason_map=reason_map,
                                      mapping=mapping)


def reconciliation_text(rec: dict, max_rows: int = 40) -> str:
    s = rec.get("summary") or {}
    lines = [
        f"COUNT RECONCILIATION · {rec.get('count_month', '')} · "
        f"matched {s.get('matched', 0)} · not found {s.get('not_found', 0)} · "
        f"variance rows {s.get('variance_rows', 0)} "
        f"(short {s.get('variance_short', 0)}, over {s.get('variance_over', 0)})",
        f"  Local qty {s.get('local_qty', 0):g} → counted {s.get('counted_qty', 0):g} "
        f"(net {s.get('net_variance', 0):+g}); Spoilage Tracker parity mismatch {s.get('spoilage_mismatches', 0)}; "
        f"missing reasons {s.get('missing_reason', 0)}",
        "",
    ]
    shown = 0
    for e in rec.get("entries") or []:
        if e.get("status") == "match" and not e.get("spoilage_mismatch"):
            continue
        if shown >= max_rows:
            lines.append("  … more rows")
            break
        shown += 1
        st_txt = ""
        if e.get("spoilage_tracked"):
            st_txt = (f" ST {e.get('spoilage_shelf', 0)}/{e.get('spoilage_back', 0)} "
                      f"(Δ {e.get('spoilage_delta'):+g})")
        var_txt = ("unknown" if e.get("status") == "unknown"
                   else f"{e.get('counted_qty', 0):g} vs {e.get('current_qty', 0):g} "
                        f"({e.get('variance', 0):+g})")
        lines.append(
            f"  [{e.get('status', ''):<8}] {e.get('item_code', ''):<16} "
            f"{(e.get('description') or '')[:34]:<34} "
            f"{(e.get('local') or {}).get('db', ''):<14} {var_txt}{st_txt} "
            f"reason={e.get('reason') or 'MISSING'}")
    return "\n".join(lines) + "\n"


def apply_count_reconciliation(reconciliation: dict, barcode_dir: str,
                               spoilage_path: str | None = None,
                               store=None, actor: str = "CoPOS Bridge Count Reconciliation",
                               allow_missing_reason: bool = False, mapping=None) -> dict:
    """Apply reconciled counts and align tracked spoilage lots (backed up first)."""
    entries = reconciliation.get("entries") or []
    missing = [e for e in entries
               if e.get("status") == "variance" and e.get("reason_required", True) and not e.get("reason")]
    invalid = [e for e in entries if e.get("reason") and e.get("reason") not in REASON_CODES]
    if invalid:
        raise ValueError("Unknown variance reason code(s): " + ", ".join(sorted({
            str(e.get("reason")) for e in invalid})))
    if missing and not allow_missing_reason:
        codes = ", ".join(str(e.get("item_code") or e.get("code")) for e in missing[:12])
        raise ValueError(f"Variance reason required before applying: {len(missing)} row(s) ({codes}).")
    comparison = {
        "count_month": reconciliation.get("count_month", ""),
        "entries": [dict(e) for e in entries if e.get("status") in ("match", "variance")],
    }
    extra = [spoilage_path] if spoilage_path and os.path.isfile(str(spoilage_path)) else []
    res = tr.apply_counts(comparison, barcode_dir, store, extra_files=extra)
    reconciled = 0
    spoilage_error = ""
    if extra:
        try:
            conn = sqlite3.connect(str(spoilage_path))
            try:
                cols = dm._ensure_spoilage_schema(conn)
                now = dm._now_iso()
                changed_any = False
                for item in res.get("items") or []:
                    upc = _clean(item.get("upc"))
                    if not upc:
                        continue
                    # Read the just-updated split from inventory so ST matches it.
                    local_entry = next((e.get("local") or {} for e in entries
                                        if _clean((e.get("local") or {}).get("upc")) == upc), {})
                    file_path = local_entry.get("file") or ""
                    shelf, back = 0, 0
                    if file_path and os.path.isfile(file_path):
                        ic = sqlite3.connect(file_path)
                        try:
                            icols = _table_columns(ic, "products")
                            if {"shelf_stock", "back_stock"} <= icols:
                                r = ic.execute("SELECT shelf_stock, back_stock FROM products WHERE upc=?",
                                               (upc,)).fetchone()
                                if r:
                                    shelf, back = jsnum.trunc_int(_num(r[0])), jsnum.trunc_int(_num(r[1]))
                            else:
                                r = ic.execute("SELECT quantity_on_hand FROM products WHERE upc=?",
                                               (upc,)).fetchone() if "quantity_on_hand" in icols else None
                                if r:
                                    shelf = jsnum.trunc_int(_num(r[0])); back = 0
                        finally:
                            ic.close()
                    if shelf + back == 0 and int(item.get("new_qty", 0)) != 0:
                        shelf = max(0, int(item.get("new_qty", 0)))
                    r = dm._reconcile_spoilage_stock(
                        conn, upc, shelf, back, local_entry.get("db", ""), cols, now)
                    if r.get("changed"):
                        reconciled += 1
                        changed_any = True
                conn.commit()
                if changed_any:
                    dm._spoilage_mark_dirty(conn)
                    conn.commit()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            spoilage_error = str(exc)
    if store is not None:
        try:
            import json
            store.audit("import", "apply-counts-reasons",
                        reconciliation.get("count_month", ""),
                        json.dumps({
                            "updated": res.get("updated", 0),
                            "spoilage_reconciled": reconciled,
                            "reasons": {str(e.get("item_code") or e.get("code")): e.get("reason")
                                        for e in entries if e.get("reason")},
                        }, sort_keys=True))
        except Exception:
            pass
    if mapping is not None:
        try:
            targets = {}
            for item in res.get("items") or []:
                upc = _clean(item.get("upc"))
                if not upc:
                    continue
                local_entry = next((e.get("local") or {} for e in entries
                                    if _clean((e.get("local") or {}).get("upc")) == upc), {})
                file_path = local_entry.get("file") or ""
                shelf, back = 0, 0
                if file_path and os.path.isfile(file_path):
                    ic = sqlite3.connect(file_path)
                    try:
                        icols = _table_columns(ic, "products")
                        if {"shelf_stock", "back_stock"} <= icols:
                            row = ic.execute("SELECT shelf_stock, back_stock FROM products WHERE upc=?",
                                             (upc,)).fetchone()
                            if row:
                                shelf, back = jsnum.trunc_int(_num(row[0])), jsnum.trunc_int(_num(row[1]))
                    finally:
                        ic.close()
                targets[upc] = (jsnum.js_round(_num(item.get("new_qty"))), shelf, back, item.get("reason") or "")
            for upc, (qty, shelf, back, reason) in targets.items():
                ref = f"{reconciliation.get('count_month', '')}{':' + reason if reason else ''}"
                mr.record_provenance(mapping, "product", upc, "quantity_on_hand", str(qty),
                                     "Barcode Inventory count reconciliation", ref, 1.0, actor)
                mr.record_provenance(mapping, "product", upc, "shelf_stock", str(shelf),
                                     "Barcode Inventory count reconciliation", ref, 1.0, actor)
                mr.record_provenance(mapping, "product", upc, "back_stock", str(back),
                                     "Barcode Inventory count reconciliation", ref, 1.0, actor)
            mapping.save()
        except Exception:
            pass
    res = dict(res)
    res.update({
        "spoilage_reconciled": reconciled,
        "spoilage_error": spoilage_error,
        "reasons": {str(e.get("item_code") or e.get("code")): e.get("reason")
                    for e in entries if e.get("reason")},
        "allow_missing_reason": allow_missing_reason,
    })
    return res
