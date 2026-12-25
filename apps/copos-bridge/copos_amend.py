#!/usr/bin/env python3
"""Amend a local CoPOS SQLite database from CoPOS export files.

This is the write-to-CoPOS side of the bridge: instead of importing CoPOS
figures into Barcode Inventory, it applies new pricing / item / movement
figures to the CoPOS database itself (e.g. ``copos-sim.db``). It is designed
for a daily manual update: preview first, then an explicit confirmed apply
with an automatic BackupLedger snapshot and restore path.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime

import backups as backups_mod
import copos_formats as fmt
import normalize as nz

AMEND_GROUPS = {
    "product": [
        "description", "department", "category_code", "brand_code",
        "vendor_code", "vendor_sku", "pack_size", "item_units",
        "food_item", "random_weight", "ebt_eligible", "discountable",
        "taxable", "shelf_tags", "receipt_desc", "location", "active",
        "alt_code",
    ],
    "pricing": [
        "unit_cost", "margin", "unit_srp", "case_cost", "case_retail",
        "qty_case", "single_item_price", "member_price",
        "sale_price", "sale_cost", "sale_starts", "sale_ends",
        "sale_with_member_disc", "sale_members_only",
        "member_sale_price", "member_sale_with_disc",
    ],
    "movement": ["sales_6mo", "date_last_sold", "date_added"],
    "stock": ["qty_on_hand", "reorder_level", "ideal_level"],
}

ALL_AMEND_FIELDS = [f for fields in AMEND_GROUPS.values() for f in fields]
FIELD_GROUP = {f: g for g, fields in AMEND_GROUPS.items() for f in fields}
NUMERIC_FIELDS = {
    "unit_cost", "margin", "unit_srp", "case_cost", "case_retail",
    "qty_case", "single_item_price", "member_price", "sale_price",
    "sale_cost", "member_sale_price", "qty_on_hand", "reorder_level",
    "ideal_level", "sales_6mo",
}
DATE_FIELDS = {
    "sale_starts", "sale_ends", "date_added", "date_last_sold",
}
BOOL_FIELDS = {
    "food_item", "random_weight", "ebt_eligible", "discountable", "taxable",
    "shelf_tags", "active", "sale_with_member_disc", "sale_members_only",
    "member_sale_with_disc",
}
APOSTROPHE_FIELDS = {"code", "alt_code", "vendor_sku", "location"}
TEXT_FIELDS = set(ALL_AMEND_FIELDS) - NUMERIC_FIELDS - DATE_FIELDS - BOOL_FIELDS
SALE_FIELDS = ["sale_price", "sale_cost", "sale_starts", "sale_ends"]
SUPPORTED_KINDS = ("items", "pricing", "movement", "sale_file")
KIND_LABELS = {
    "items": "Items / XLSX snapshot",
    "pricing": "IPTMP price file",
    "movement": "Movement report",
    "sale_file": "Sale file",
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clean_code(raw) -> str:
    s = nz.clean_text(raw)
    return s.lstrip("'").strip() if s.startswith("'") else s


def _convert_item_field(field: str, raw):
    if raw is None:
        return None
    if field in NUMERIC_FIELDS:
        return nz.parse_number(raw)
    if field in DATE_FIELDS:
        return nz.parse_date_iso(raw) or None
    if field in BOOL_FIELDS:
        s = nz.clean_text(raw)
        if not s:
            return None
        if field == "taxable" and re.match(r"^Y\d+$", s, re.I):
            return s.upper()
        return nz.yn(s, "") or None
    if field == "description":
        return nz.clean_description(raw) or None
    s = nz.clean_text(raw)
    if field in APOSTROPHE_FIELDS:
        s = s.lstrip("'").strip()
    return s or None


def _fields_from_item_row(raw: dict) -> dict:
    out = {}
    for field in ALL_AMEND_FIELDS:
        if field not in raw:
            continue
        val = _convert_item_field(field, raw.get(field))
        if val is not None:
            out[field] = val
    return out


def _row_code(raw: dict) -> str:
    return _clean_code(raw.get("code") or raw.get("item_code") or raw.get("upc") or "")


def parse_amend_file(path: str) -> dict:
    """Parse one CoPOS export file into normalized amend rows + kind."""
    path = os.path.abspath(str(path or ""))
    if not os.path.isfile(path):
        raise FileNotFoundError(f"File not found: {path}")
    low = path.lower()
    warnings: list[str] = []
    if low.endswith((".xlsx", ".xlsm")):
        import copos_xlsx
        meta, raw_rows = copos_xlsx.read_copos_item_xlsx(path)
        rows = [{"code": _row_code(r), "fields": _fields_from_item_row(r)} for r in raw_rows]
        kind = "items"
    elif low.endswith(".xls"):
        raise ValueError("Legacy .xls is not supported — save the workbook as .xlsx first.")
    else:
        kind = fmt.detect_kind(path)
        if kind not in SUPPORTED_KINDS:
            raise ValueError(
                f"Unsupported CoPOS amend file kind '{kind}'. Supported: "
                "ITEMS###.TXT or CoPOS 4.1 .xlsx, IPTMP###.TXT pricing, "
                "movement report, SA######.TXT sale file.")
        rows = []
        if kind == "items":
            raw_rows = fmt.parse_table_file(path, fmt.ITEM_COLUMNS)
            for r in raw_rows:
                rows.append({"code": _row_code(r), "fields": _fields_from_item_row(r)})
        elif kind == "pricing":
            for r in fmt.parse_pricing_text(fmt._read_text(path)):
                code = _clean_code(r.get("code"))
                fields = {}
                for f in ("unit_cost", "unit_srp", "qty_case", "case_cost", "case_retail"):
                    val = nz.parse_number(r.get(f))
                    if val is not None:
                        fields[f] = val
                rows.append({"code": code, "fields": fields})
        elif kind == "movement":
            for r in fmt.parse_movement_text(fmt._read_text(path)):
                code = _clean_code(r.get("code"))
                fields = {}
                val = nz.parse_number(r.get("sold_6mo"))
                if val is not None:
                    fields["sales_6mo"] = val
                for src, dst in (("date_last_sold", "date_last_sold"), ("date_added", "date_added")):
                    d = nz.parse_date_iso(r.get(src) or "")
                    if d:
                        fields[dst] = d
                rows.append({"code": code, "fields": fields})
        elif kind == "sale_file":
            for r in fmt.parse_sale_file_text(fmt._read_text(path)):
                code = _clean_code(r.get("code"))
                fields = {}
                for src, dst in (("sale_price", "sale_price"), ("sale_cost", "sale_cost")):
                    val = nz.parse_number(r.get(src))
                    if val is not None:
                        fields[dst] = val
                for src, dst in (("starts_on", "sale_starts"), ("ends_on", "sale_ends")):
                    d = nz.parse_date_iso(r.get(src) or "")
                    if d:
                        fields[dst] = d
                rows.append({"code": code, "fields": fields})
    cleaned = []
    by_code: dict[str, dict] = {}
    order: list[str] = []
    dup_count = 0
    for r in rows:
        code = r.get("code") or ""
        if not code:
            warnings.append("Skipped a row with no item code.")
            continue
        fields = r.get("fields") or {}
        if not fields:
            warnings.append(f"{code}: no amendable values in row (skipped).")
            continue
        if code in by_code:
            dup_count += 1
            by_code[code]["fields"].update(fields)
        else:
            by_code[code] = {"code": code, "fields": dict(fields)}
            order.append(code)
    for code in order:
        cleaned.append(by_code[code])
    if dup_count:
        warnings.append(f"Merged {dup_count} duplicate source row(s) with the same item code (later values win).")
    if not cleaned:
        raise ValueError("No usable amend rows found in file.")
    return {
        "kind": kind, "label": KIND_LABELS.get(kind, kind),
        "source_file": os.path.basename(path), "path": path,
        "rows": cleaned, "warnings": warnings,
    }


def selected_amend_fields(kind: str, groups=None) -> list[str]:
    if kind not in SUPPORTED_KINDS:
        raise ValueError(f"Unsupported amend kind: {kind}")
    if kind == "items":
        chosen = groups if groups is not None else list(AMEND_GROUPS.keys())
        if isinstance(chosen, str):
            chosen = [chosen]
        chosen = [g for g in chosen if g in AMEND_GROUPS]
        if not chosen:
            raise ValueError("Select at least one amend field group (product, pricing, movement, stock).")
        allowed = []
        for g in AMEND_GROUPS:
            if g in chosen:
                allowed.extend(AMEND_GROUPS[g])
        return allowed
    if kind == "pricing":
        return list(AMEND_GROUPS["pricing"])
    if kind == "movement":
        return list(AMEND_GROUPS["movement"])
    if kind == "sale_file":
        return list(SALE_FIELDS)
    return []


def load_copos_target_items(db_path: str) -> list[dict]:
    path = os.path.abspath(str(db_path or ""))
    if not os.path.isfile(path):
        raise FileNotFoundError(f"CoPOS database not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(items)").fetchall()}
        if not cols or "code" not in cols or "description" not in cols:
            raise ValueError(f"Not a CoPOS items database (missing items table): {path}")
        return [dict(r) for r in conn.execute("SELECT * FROM items ORDER BY code").fetchall()]
    finally:
        conn.close()


def _code_candidates(raw: str) -> list[str]:
    code = _clean_code(raw)
    if not code:
        return []
    out: list[str] = []

    def add(c: str) -> None:
        c = nz.clean_text(c)
        if c and c not in out:
            out.append(c)

    add(code)
    if code.isdigit():
        stripped = code.lstrip("0")
        for n in (8, 12, 13, 14):
            if len(code) >= n:
                add(code[-n:])
        if len(code) == 12:
            add("0" + code)
        if len(code) == 13 and code.startswith("0"):
            add(code[1:])
        if stripped and 1 <= len(stripped) <= 7:
            add("." + stripped)
    for cross in nz.plu_crosscheck_candidates(raw):
        add(cross)
    return out


def _same_value(field: str, old, new) -> bool:
    if old is None or old == "":
        return new is None or new == ""
    if field in NUMERIC_FIELDS:
        try:
            return abs(float(old) - float(new)) < 1e-9
        except (TypeError, ValueError):
            return str(old) == str(new)
    return str(old).strip() == str(new).strip()


def build_amend_plan(parsed: dict, target_rows: list[dict], groups=None,
                     allow_new: bool = False) -> dict:
    kind = parsed["kind"]
    selected = selected_amend_fields(kind, groups)
    selected_set = set(selected)
    exact: dict[str, dict] = {}
    canonical: dict[str, dict] = {}
    alt_exact: dict[str, dict] = {}
    alt_canonical: dict[str, dict] = {}
    for row in target_rows:
        code = nz.clean_text(row.get("code"))
        if not code:
            continue
        exact.setdefault(code, row)
        exact.setdefault(code.lower(), row)
        ck = nz.canonical_code(code)
        if ck:
            canonical.setdefault(ck, row)
        alt = _clean_code(row.get("alt_code") or "")
        if alt:
            alt_exact.setdefault(alt, row)
            alt_exact.setdefault(alt.lower(), row)
            ack = nz.canonical_code(alt)
            if ack:
                alt_canonical.setdefault(ack, row)

    def find_target(raw_code: str):
        candidates = _code_candidates(raw_code)
        for c in candidates:
            if c in exact:
                return exact[c]
            if c.lower() in exact:
                return exact[c.lower()]
            if c in alt_exact:
                return alt_exact[c]
            if c.lower() in alt_exact:
                return alt_exact[c.lower()]
        for c in candidates:
            ck = nz.canonical_code(c)
            if ck in canonical:
                return canonical[ck]
            if ck in alt_canonical:
                return alt_canonical[ck]
        ck = nz.canonical_code(raw_code)
        if ck in canonical:
            return canonical[ck]
        if ck in alt_canonical:
            return alt_canonical[ck]
        return None

    entries: list[dict] = []
    counts = {
        "source_rows": len(parsed.get("rows") or []), "update": 0,
        "unchanged": 0, "new": 0, "unknown": 0, "errors": 0,
        "changed_fields": 0,
    }
    seen_targets: dict[str, str] = {}
    warnings = list(parsed.get("warnings") or [])
    for src in parsed.get("rows") or []:
        code = src.get("code") or ""
        fields_in = src.get("fields") or {}
        fields = {k: v for k, v in fields_in.items()
                  if k in selected_set and v is not None and v != ""}
        if not fields:
            counts["errors"] += 1
            entries.append({
                "status": "unchanged", "source_code": code, "target_code": "",
                "description": "", "changes": [], "fields": {},
                "warning": "No values for the selected field group(s).",
            })
            continue
        target = find_target(code)
        if target:
            tcode = str(target.get("code") or "")
            if tcode in seen_targets:
                warnings.append(
                    f"{code} and {seen_targets[tcode]} both match CoPOS item {tcode}; later row wins.")
            seen_targets[tcode] = code
            changes = []
            updates = {}
            for field in selected:
                if field not in fields:
                    continue
                old = target.get(field)
                new = fields[field]
                if _same_value(field, old, new):
                    continue
                changes.append({"field": field, "old": old, "new": new})
                updates[field] = new
            if changes:
                counts["update"] += 1
                counts["changed_fields"] += len(changes)
                entries.append({
                    "status": "update", "source_code": code, "target_code": tcode,
                    "description": str(target.get("description") or ""),
                    "base_rev": target.get("rev"),
                    "changes": changes, "fields": updates,
                })
            else:
                counts["unchanged"] += 1
                entries.append({
                    "status": "unchanged", "source_code": code, "target_code": tcode,
                    "description": str(target.get("description") or ""),
                    "changes": [], "fields": {},
                })
        else:
            if kind == "items" and fields.get("description"):
                counts["new"] += 1
                entries.append({
                    "status": "new", "source_code": code, "target_code": code,
                    "description": str(fields.get("description") or ""),
                    "base_rev": None, "changes": [
                        {"field": f, "old": None, "new": fields[f]} for f in selected if f in fields
                    ], "fields": fields,
                    "warning": "" if allow_new else "New item — skipped unless Allow creating new items is checked.",
                })
            else:
                counts["unknown"] += 1
                entries.append({
                    "status": "unknown", "source_code": code, "target_code": "",
                    "description": str(fields.get("description") or ""),
                    "changes": [], "fields": {},
                    "warning": ("New item requires a description to create." if kind == "items"
                                else f"{KIND_LABELS.get(kind, kind)} cannot create new CoPOS items."),
                })
    if kind == "items":
        if counts["new"]:
            warnings.append(
                f"{counts['new']} new item code(s) are not in the CoPOS database; "
                "enable 'Allow creating new items' and confirm to insert them.")
        if counts["unknown"]:
            warnings.append(f"{counts['unknown']} source code(s) did not match a CoPOS item and will be skipped.")
    elif counts["unknown"]:
        warnings.append(f"{counts['unknown']} source code(s) did not match a CoPOS item and will be skipped.")
    if counts["update"]:
        warnings.append(
            f"{counts['update']} existing CoPOS item(s) will be permanently amended "
            f"({counts['changed_fields']} field change(s)). An automatic backup is taken before writing.")
    return {
        "kind": kind, "label": parsed.get("label") or KIND_LABELS.get(kind, kind),
        "source_file": parsed.get("source_file") or "",
        "groups": list(groups) if isinstance(groups, (list, tuple)) else groups,
        "selected_fields": selected, "allow_new": bool(allow_new),
        "entries": entries, "counts": counts, "warnings": warnings,
    }


def apply_copos_amend(plan: dict, target_db_path: str, store=None) -> dict:
    target = os.path.abspath(str(target_db_path or ""))
    if not os.path.isfile(target):
        raise FileNotFoundError(f"CoPOS database not found: {target}")
    update_entries = [e for e in plan.get("entries") or [] if e["status"] == "update"]
    new_entries = [e for e in plan.get("entries") or []
                   if e["status"] == "new" and plan.get("allow_new")
                   and e["fields"].get("description")]
    if not update_entries and not new_entries:
        return {
            "updated": 0, "added": 0, "unchanged": int((plan.get("counts") or {}).get("unchanged", 0)),
            "skipped": len(plan.get("entries") or []), "errors": int((plan.get("counts") or {}).get("errors", 0)),
            "backup_id": "", "backup_dir": "", "target_db": target,
            "entries": plan.get("entries") or [],
        }
    ts = _now_iso()
    summary = {
        "target_db": target, "kind": plan.get("kind", ""),
        "source_file": plan.get("source_file", ""),
        "selected_fields": plan.get("selected_fields") or [],
        "updated": len(update_entries), "added": len(new_entries),
        "unchanged": int((plan.get("counts") or {}).get("unchanged", 0)),
        "skipped": int((plan.get("counts") or {}).get("new", 0) + (plan.get("counts") or {}).get("unknown", 0)
                       - len(new_entries)),
    }
    ledger = backups_mod.BackupLedger(target)
    rec = ledger.create(
        "amend-copos", target, [target],
        source_files=[os.path.basename(plan.get("source_file") or "")],
        metadata={"kind": plan.get("kind", ""), "groups": plan.get("groups"),
                  "selected_fields": plan.get("selected_fields") or [],
                  "source_file": plan.get("source_file", "")},
        summary=summary, event="import",
    )
    backup_id, backup_dir = rec["id"], rec["backup_dir"]
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    updated = added = 0
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(items)").fetchall()}
        next_int = 0
        if "item_int" in cols:
            row = conn.execute("SELECT COALESCE(MAX(item_int), 0) FROM items").fetchone()
            next_int = int(row[0] or 0) + 1
        conn.execute("BEGIN IMMEDIATE")
        for e in update_entries:
            tcode = e["target_code"]
            fields = {k: v for k, v in (e.get("fields") or {}).items() if k in cols}
            if not fields:
                continue
            sets = [f"{k}=?" for k in fields]
            vals = list(fields.values())
            if "updated_at" in cols:
                sets.append("updated_at=?"); vals.append(ts)
            if "rev" in cols:
                sets.append("rev=COALESCE(rev, 0)+1")
            conn.execute(f"UPDATE items SET {', '.join(sets)} WHERE code=?", vals + [tcode])
            updated += 1
        for e in new_entries:
            tcode = e["target_code"]
            fields = {k: v for k, v in (e.get("fields") or {}).items() if k in cols}
            fields["code"] = tcode
            fields.setdefault("active", "Y")
            fields.setdefault("food_item", "Y")
            fields.setdefault("item_units", "EA")
            fields.setdefault("department", "1")
            if "item_int" in cols:
                fields.setdefault("item_int", next_int)
                next_int += 1
            if "created_at" in cols:
                fields.setdefault("created_at", ts)
            if "updated_at" in cols:
                fields["updated_at"] = ts
            if "rev" in cols:
                fields["rev"] = 0
            keys = [k for k in fields if k in cols]
            conn.execute(
                f"INSERT INTO items({', '.join(keys)}) VALUES({', '.join('?' for _ in keys)})",
                [fields[k] for k in keys])
            added += 1
        conn.commit()
    except Exception:
        conn.rollback()
        ledger.finalize(backup_id, summary={**summary, "error": True}, status="failed")
        raise
    finally:
        conn.close()
    final = {
        "updated": updated, "added": added, "unchanged": summary["unchanged"],
        "skipped": summary["skipped"],
        "errors": int((plan.get("counts") or {}).get("errors", 0)),
        "backup_id": backup_id, "backup_dir": backup_dir, "target_db": target,
        "entries": plan.get("entries") or [],
    }
    ledger.finalize(backup_id, summary={**summary, "updated": updated, "added": added}, status="applied")
    if store is not None:
        try:
            store.audit("amend", "apply", target, json.dumps({
                "backup_id": backup_id, "updated": updated, "added": added,
                "kind": plan.get("kind"), "source_file": plan.get("source_file"),
            }))
        except Exception:
            pass
    return final
