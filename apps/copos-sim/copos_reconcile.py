"""Clean-room App inventory <-> CoPOS catalog reconciliation.

Read-only helper used by the simulator report and tests. It shows where the
barcode-inventory catalog and the CoPOS item database disagree so either side
can be cleaned using the existing bridge workflows:

* app items absent from CoPOS -> Export to CoPOS / bridge export
* CoPOS movers absent from app -> bridge Import / Default staging
* cost / SRP / description differences -> bridge Import overwrite / Populate
"""
from __future__ import annotations

from copos_sim_db import canonical_code, parse_number, plu_crosscheck_candidates

def _num(value):
    return parse_number(value)

def _clean(value):
    return str("" if value is None else value).strip()

def _candidate_keys(code):
    raw = _clean(code).replace("'", "")
    keys = []
    def add(v):
        if v and v not in keys:
            keys.append(v)
    add(canonical_code(raw))
    for cand in plu_crosscheck_candidates(raw):
        add(canonical_code(cand))
    return keys

def reconcile_catalogs(app_items, copos_items, limit=40):
    """Compare app-source rows and CoPOS item rows using exact + PLU matching."""
    copos_by_key = {}
    for row in copos_items:
        if not isinstance(row, dict):
            row = dict(row)
        if str(row.get("active") or "Y").upper().startswith("N"):
            continue
        code = _clean(row.get("code"))
        for key in _candidate_keys(code):
            copos_by_key.setdefault(key, row)
        alt = _clean(row.get("alt_code"))
        if alt:
            for key in _candidate_keys(alt):
                copos_by_key.setdefault(key, row)

    matched_keys = set()
    app_only = []
    cost_mismatches = []
    srp_mismatches = []
    desc_mismatches = []
    plu_matches = 0
    matched = 0
    for row in app_items:
        code = _clean(row.get("code") or row.get("upc"))
        keys = _candidate_keys(code)
        copos = None
        exact_hit = False
        exact_key = canonical_code(code)
        for key in keys:
            copos = copos_by_key.get(key)
            if copos is not None:
                exact_hit = (key == exact_key)
                break
        if copos is None:
            app_only.append({
                "category": "app_only", "code": code,
                "description": _clean(row.get("description") or row.get("title")),
                "detail": "Not in CoPOS active items (use Export to CoPOS / bridge export)",
            })
            continue
        matched += 1
        copos_code = _clean(copos.get("code"))
        ckeys = set(_candidate_keys(copos_code))
        if not exact_hit:
            plu_matches += 1
        matched_keys.update(ckeys)
        desc_app = _clean(row.get("description") or row.get("title"))
        desc_copos = _clean(copos.get("description"))
        if desc_app and desc_copos and desc_app.casefold() != desc_copos.casefold():
            desc_mismatches.append({
                "category": "description_mismatch", "code": code,
                "description": desc_app,
                "detail": f"App '{desc_app[:48]}' vs CoPOS '{desc_copos[:48]}' (match {copos_code})",
            })
        a_cost, c_cost = _num(row.get("unit_cost") if row.get("unit_cost") is not None else row.get("cost")), _num(copos.get("unit_cost"))
        if a_cost is not None and c_cost is not None and abs(a_cost - c_cost) > 0.005:
            cost_mismatches.append({
                "category": "cost_mismatch", "code": code,
                "description": desc_app,
                "detail": f"App {a_cost:.2f} vs CoPOS {c_cost:.2f} (match {copos_code})",
            })
        a_srp, c_srp = _num(row.get("unit_srp") if row.get("unit_srp") is not None else row.get("price")), _num(copos.get("unit_srp"))
        if a_srp is not None and c_srp is not None and abs(a_srp - c_srp) > 0.005:
            srp_mismatches.append({
                "category": "srp_mismatch", "code": code,
                "description": desc_app,
                "detail": f"App {a_srp:.2f} vs CoPOS {c_srp:.2f} (match {copos_code})",
            })

    copos_only = []
    movers = []
    for row in copos_items:
        if not isinstance(row, dict):
            row = dict(row)
        if str(row.get("active") or "Y").upper().startswith("N"):
            continue
        code = _clean(row.get("code"))
        ckeys = set(_candidate_keys(code))
        if ckeys & matched_keys:
            continue
        if _clean(row.get("alt_code")):
            if set(_candidate_keys(row.get("alt_code"))) & matched_keys:
                continue
        rec = {
            "category": "copos_only", "code": code,
            "description": _clean(row.get("description")),
            "detail": "CoPOS active item missing from app (bridge Import / Default staging)",
        }
        copos_only.append(rec)
        try:
            s6 = float(row.get("sales_6mo") or 0)
        except (TypeError, ValueError):
            s6 = 0.0
        if s6 > 0:
            movers.append({**rec, "detail": f"CoPOS mover: 6-mo sales {s6:g} — import into app / Default"})

    def _take(rows):
        return rows[:max(0, int(limit))]

    summary = {
        "app_items": len(app_items),
        "copos_items": sum(1 for r in (dict(x) if not isinstance(x, dict) else x for x in copos_items)
                           if not str(r.get("active") or "Y").upper().startswith("N")),
        "matched": matched,
        "plu_matches": plu_matches,
        "app_only": len(app_only),
        "copos_only": len(copos_only),
        "copos_movers_only": len(movers),
        "cost_mismatch": len(cost_mismatches),
        "srp_mismatch": len(srp_mismatches),
        "description_mismatch": len(desc_mismatches),
    }
    rows = _take(app_only) + _take(copos_only) + _take(cost_mismatches) + _take(srp_mismatches)
    return {"summary": summary, "rows": rows, "app_only": app_only, "copos_only": copos_only,
            "movers": movers, "cost_mismatches": cost_mismatches, "srp_mismatches": srp_mismatches,
            "description_mismatches": desc_mismatches}


def reconcile_text(result: dict) -> str:
    s = result.get("summary") or {}
    lines = [
        "CLEAN-ROOM APP INVENTORY <-> CoPOS CATALOG AUDIT",
        f"App items: {s.get('app_items', 0)} · CoPOS active items: {s.get('copos_items', 0)} · matched: {s.get('matched', 0)} (PLU-alias matches {s.get('plu_matches', 0)})",
        f"Missing from CoPOS: {s.get('app_only', 0)}  (use Export → CoPOS / bridge export to add)",
        f"CoPOS-only active items: {s.get('copos_only', 0)}  (movers with 6-mo sales: {s.get('copos_movers_only', 0)}; use bridge Import / Default staging)",
        f"Value mismatches: cost {s.get('cost_mismatch', 0)} · SRP {s.get('srp_mismatch', 0)} · description {s.get('description_mismatch', 0)}  (use bridge Import overwrite or Populate from CoPOS)",
        "",
    ]
    def section(title, rows, maxn=12):
        if not rows: return
        lines.append(title)
        for r in rows[:maxn]:
            lines.append(f"  {r.get('code', ''):<16} {(r.get('description') or '')[:34]:<34} {r.get('detail') or ''}")
        if len(rows) > maxn:
            lines.append(f"  … {len(rows) - maxn} more")
        lines.append("")
    section("APP ITEMS MISSING FROM CoPOS", result.get("app_only") or [])
    section("CoPOS MOVERS MISSING FROM APP", result.get("movers") or [])
    section("CoPOS-ONLY ACTIVE ITEMS", result.get("copos_only") or [])
    section("COST MISMATCHES", result.get("cost_mismatches") or [])
    section("SRP MISMATCHES", result.get("srp_mismatches") or [])
    section("DESCRIPTION MISMATCHES", result.get("description_mismatches") or [])
    if len(lines) <= 6:
        lines.append("No differences found in the compared catalogs.")
    return "\n".join(lines) + "\n"
