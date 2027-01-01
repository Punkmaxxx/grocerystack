"""Local desktop view/export of the Unified Operations Ledger.

The full cross-system ledger lives in the web Worker (`/api/ops-ledger`).
On desktop, the bridge staging store `audit_log` records every import/export
apply, daily movement apply, count reconciliation apply, price pull/apply and
amend action; this module maps those rows into the same ledger event shape
for local preview, text listing and CSV/JSON export.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os

from store import BridgeStore


def _clean(value, max_len=200):
    return str(value if value is not None else "").strip()[:max_len]


def _now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _category_for(direction: str, action: str) -> tuple[str, str]:
    d = _clean(direction, 30).lower()
    a = _clean(action, 80).lower()
    if "price" in a or "price" in d:
        return "pricing", "copos-bridge"
    if "count" in a or "count" in d:
        return "counts", "copos-bridge"
    if "movement" in a or "daily" in a:
        return "movement", "copos-bridge"
    if "amend" in d or "amend" in a:
        return "copos", "copos-bridge"
    if "export" in d:
        return "bridge", "copos-bridge"
    if "import" in d:
        return "bridge", "copos-bridge"
    return "other", "copos-bridge"


def _row_to_entry(row: dict) -> dict:
    rid = row.get("id")
    direction = _clean(row.get("direction"), 30)
    action = _clean(row.get("action"), 80)
    target = _clean(row.get("target"), 200)
    detail = _clean(row.get("detail"), 4000)
    at = _clean(row.get("at"), 40) or _now_iso()
    category, source = _category_for(direction, action)
    outcome = "error" if any(x in detail.lower() for x in ("error", "failed", "failure")) else "ok"
    full_action = f"{direction}:{action}" if direction and not action.startswith(direction) else action or "operation"
    return {
        "event_key": f"op:v1:local-audit:{rid}",
        "occurred_at": at,
        "ingested_at": _now_iso(),
        "store_day": at[:10],
        "source_system": source,
        "source_app": "desktop",
        "category": category,
        "action": full_action,
        "outcome": outcome,
        "actor": "desktop bridge",
        "actor_role": "desktop",
        "actor_id": 0,
        "db_slug": "",
        "entity_type": "bridge_target",
        "entity_key": target,
        "reference": f"audit:{rid}",
        "detail": detail or target,
        "qty_delta": None,
        "amount_delta": None,
        "before": None,
        "after": None,
        "source_ref": f"bridge.audit_log:{rid}",
        "source_table": "audit_log",
        "source_row_id": str(rid),
        "metadata": {"direction": direction, "action": action, "target": target},
    }


def build_local_ledger(store: BridgeStore, limit: int = 500, category: str = "",
                       search: str = "") -> dict:
    """Read recent bridge audit_log rows and map them to ledger event shape."""
    rows = store.conn.execute("SELECT id, at, direction, action, target, detail FROM audit_log ORDER BY id DESC LIMIT ?",
                              (max(1, int(limit or 500)),)).fetchall()
    entries = [_row_to_entry(dict(r)) for r in rows]
    cat = _clean(category, 40).lower()
    if cat and cat != "all":
        entries = [e for e in entries if e["category"] == cat]
    q = _clean(search, 120).lower()
    if q:
        entries = [e for e in entries if q in (e["detail"] + " " + e["entity_key"] + " " + e["action"] + " " + e["reference"]).lower()]
    by_category: dict[str, int] = {}
    by_outcome: dict[str, int] = {}
    for e in entries:
        by_category[e["category"]] = by_category.get(e["category"], 0) + 1
        by_outcome[e["outcome"]] = by_outcome.get(e["outcome"], 0) + 1
    return {
        "generated_at": _now_iso(),
        "entries": entries,
        "summary": {
            "total": len(entries),
            "earliest": entries[-1]["occurred_at"] if entries else "",
            "latest": entries[0]["occurred_at"] if entries else "",
            "by_category": by_category,
            "by_outcome": by_outcome,
            "source": "local bridge audit_log (desktop preview; full cross-system ledger in web Ops Ledger tab)",
        },
    }


def ops_ledger_text(result: dict, max_rows: int = 50) -> str:
    s = result.get("summary") or {}
    lines = ["UNIFIED OPS LEDGER (desktop local bridge audit preview)",
             f"Generated {result.get('generated_at', '')} · {s.get('total', 0)} event(s)" +
             f" · categories: {', '.join(f'{k}={v}' for k, v in (s.get('by_category') or {}).items()) or 'none'}"]
    entries = result.get("entries") or []
    if not entries:
        lines.append("No local bridge audit events found.")
        return "\n".join(lines) + "\n"
    for e in entries[:max_rows]:
        qty = f" Δqty={e['qty_delta']:g}" if e.get("qty_delta") is not None else ""
        lines.append(f"  {e['occurred_at']} [{e['category']}] {e['action']} {e.get('entity_key') or '—'}"
                     f" — {e.get('detail') or ''}{qty}")
    if len(entries) > max_rows:
        lines.append(f"  … {len(entries) - max_rows} more")
    return "\n".join(lines) + "\n"


def export_ledger_json(result: dict, path: str) -> dict:
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".json"):
        out = os.path.join(str(out), "ops-ledger-desktop.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
        fh.write("\n")
    return {"file": os.path.abspath(out), "entries": len(result.get("entries") or [])}


def export_ledger_csv(result: dict, path: str) -> dict:
    out = path
    if os.path.isdir(out) or not str(out).lower().endswith(".csv"):
        out = os.path.join(str(out), "ops-ledger-desktop.csv")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    cols = ["occurred_at", "store_day", "category", "action", "source_system", "source_app", "outcome",
            "actor", "actor_role", "db_slug", "entity_type", "entity_key", "reference", "detail",
            "qty_delta", "amount_delta", "source_ref"]
    with open(out, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for e in result.get("entries") or []:
            writer.writerow(e)
    return {"file": os.path.abspath(out), "entries": len(result.get("entries") or [])}
