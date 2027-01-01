"""Shared mapping registry helpers for the desktop/local bridge.

The existing ``copos-mapping.json`` (``MappingConfig``) is also the local
registry store and carries four shared sections:

* ``categories``   - local Barcode Inventory category → CoPOS category fields,
* ``locations``    - aisle database slug → CoPOS department / location,
* ``plu_aliases``  - explicit canonical-key ↔ alias code mappings for PLU /
  alternate-code matching,
* ``field_provenance`` - per-field source/system provenance records.

The web bridge stores the same normalized schema in D1 (migration 0025) and
bridges can exchange registry JSON via CLI/UI import/export.
"""
from __future__ import annotations

from datetime import datetime, timezone

import normalize as nz

DEFAULT_SETTINGS = {
    "default_department": "1",
    "default_vendor": "UNFI",
    "default_margin": 33.0,
    "default_food": "Y",
    "default_ebt": "Y",
    "default_discountable": "Y",
    "default_taxable": "N",
    "default_shelf_tags": "Y",
    "default_expiry_days": "",
    "default_units": "EA",
    "target_label": "copos-import",
    "random_weight_categories": ["Produce", "Bulk", "Meat & Seafood", "Deli", "Bakery"],
}


def _clean(v, max_len=200):
    return str("" if v is None else v).strip()[:max_len]


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _data(mapping):
    if mapping is None:
        return {}
    if hasattr(mapping, "data") and isinstance(mapping.data, dict):
        return mapping.data
    return mapping if isinstance(mapping, dict) else {}


def _yn(v, fallback="N"):
    s = _clean(v, 1).upper()
    return s if s in ("Y", "N") else fallback


def normalize_category(name, entry=None):
    e = entry if isinstance(entry, dict) else {}
    return {
        "code": _clean(e.get("code") or "", 8).upper(),
        "description": _clean(e.get("description") or "", 30),
        "department": _clean(e.get("department") or "1", 4) or "1",
        "food": _yn(e.get("food"), "Y"),
        "random_weight": _yn(e.get("random_weight"), "N"),
        "margin": float(e.get("margin")) if e.get("margin") not in (None, "") else 33.0,
        "active": 0 if (e.get("active") is False or str(e.get("active")).lower() in ("0", "false", "no")) else 1,
    }


def normalize_location(entry=None):
    e = entry if isinstance(entry, dict) else {}
    slug = _clean(e.get("db_slug") or e.get("slug") or e.get("source_slug"), 120).lower()
    return {
        "db_slug": slug,
        "db_label": _clean(e.get("db_label") or e.get("label"), 120),
        "copos_department": _clean(e.get("copos_department") or e.get("department") or "1", 4) or "1",
        "copos_location": _clean(e.get("copos_location") or e.get("location"), 20),
        "note": _clean(e.get("note"), 300),
        "active": 0 if (e.get("active") is False or str(e.get("active")).lower() in ("0", "false", "no")) else 1,
    }


def normalize_alias(entry=None):
    e = entry if isinstance(entry, dict) else {}
    canonical = _clean(e.get("canonical_key") or e.get("upc") or e.get("canonical"), 80)
    alias = _clean(e.get("alias_code") or e.get("alias") or e.get("code"), 80)
    if not canonical and alias:
        canonical = nz.canonical_code(alias)
    kind = _clean(e.get("alias_kind") or e.get("kind") or "plu", 20).lower()
    if kind not in ("plu", "alt_code", "upc", "gtin", "vendor"):
        kind = "plu"
    return {
        "canonical_key": canonical,
        "alias_code": alias,
        "alias_kind": kind,
        "label": _clean(e.get("label") or e.get("title"), 160),
        "note": _clean(e.get("note"), 300),
        "active": 0 if (e.get("active") is False or str(e.get("active")).lower() in ("0", "false", "no")) else 1,
    }


def normalize_provenance(entry=None):
    e = entry if isinstance(entry, dict) else {}
    try:
        conf = float(e.get("confidence", 1.0))
    except (TypeError, ValueError):
        conf = 1.0
    return {
        "entity_type": _clean(e.get("entity_type") or "product", 40) or "product",
        "entity_key": _clean(e.get("entity_key") or e.get("upc") or e.get("key"), 120),
        "field_name": _clean(e.get("field_name") or e.get("field"), 80),
        "value": _clean(e.get("value"), 200),
        "source_system": _clean(e.get("source_system") or e.get("source"), 80),
        "source_ref": _clean(e.get("source_ref") or e.get("ref"), 200),
        "confidence": max(0.0, min(1.0, conf)),
        "seen_at": _clean(e.get("seen_at") or e.get("updated_at"), 40),
        "updated_at": _clean(e.get("updated_at"), 40),
        "updated_by": _clean(e.get("updated_by"), 80),
    }


def ensure_registry(mapping):
    """Make sure the mapping data has the registry sections (dict/list)."""
    data = _data(mapping)
    if data is None:
        return {}
    if not isinstance(data.get("locations"), dict):
        data["locations"] = {}
    if not isinstance(data.get("plu_aliases"), list):
        data["plu_aliases"] = []
    if not isinstance(data.get("field_provenance"), list):
        data["field_provenance"] = []
    return data


def registry_snapshot(mapping):
    data = ensure_registry(mapping)
    defaults = {k: data.get(k, v) for k, v in DEFAULT_SETTINGS.items()}
    cats = {}
    for name, entry in (data.get("categories") or {}).items():
        nm = _clean(name, 160)
        if nm:
            cats[nm] = normalize_category(nm, entry)
    locs = {}
    for slug, entry in (data.get("locations") or {}).items():
        e = normalize_location({**(entry if isinstance(entry, dict) else {}), "db_slug": slug})
        if e["db_slug"]:
            locs[e["db_slug"]] = e
    aliases = []
    for a in data.get("plu_aliases") or []:
        e = normalize_alias(a)
        if e["canonical_key"] and e["alias_code"]:
            aliases.append(e)
    prov = []
    for p in data.get("field_provenance") or []:
        e = normalize_provenance(p)
        if e["entity_key"] and e["field_name"] and e["source_system"]:
            prov.append(e)
    return {
        "version": 1,
        "defaults": defaults,
        "categories": cats,
        "locations": locs,
        "plu_aliases": aliases,
        "field_provenance": prov,
    }


def set_category(mapping, name, entry=None, active=None, save=False):
    data = ensure_registry(mapping)
    nm = _clean(name, 160)
    if not nm:
        raise ValueError("Category name is required.")
    cur = normalize_category(nm, (data.get("categories") or {}).get(nm) or {})
    cur.update(normalize_category(nm, entry or {}))
    if active is not None:
        cur["active"] = 1 if active else 0
    data.setdefault("categories", {})[nm] = cur
    if save and hasattr(mapping, "save"):
        mapping.save()
    return cur


def set_location(mapping, db_slug=None, entry=None, active=None, save=False):
    data = ensure_registry(mapping)
    raw = {**(entry if isinstance(entry, dict) else {})}
    if db_slug:
        raw["db_slug"] = db_slug
    slug = _clean(raw.get("db_slug"), 120).lower()
    if not slug:
        raise ValueError("db_slug is required.")
    cur = normalize_location({**(((data.get("locations") or {}).get(slug)) or {}), **raw})
    if active is not None:
        cur["active"] = 1 if active else 0
    data.setdefault("locations", {})[slug] = cur
    if save and hasattr(mapping, "save"):
        mapping.save()
    return cur


def add_alias(mapping, canonical_key, alias_code, alias_kind="plu", label="", note="", active=True, save=False):
    data = ensure_registry(mapping)
    entry = normalize_alias({
        "canonical_key": canonical_key, "alias_code": alias_code, "alias_kind": alias_kind,
        "label": label, "note": note, "active": 1 if active else 0,
    })
    if not entry["canonical_key"] or not entry["alias_code"]:
        raise ValueError("canonical_key and alias_code are required.")
    aliases = data.setdefault("plu_aliases", [])
    for i, cur in enumerate(aliases):
        if normalize_alias(cur)["canonical_key"] == entry["canonical_key"] and \
                normalize_alias(cur)["alias_code"] == entry["alias_code"]:
            aliases[i] = entry
            break
    else:
        aliases.append(entry)
    if save and hasattr(mapping, "save"):
        mapping.save()
    return entry


def remove_alias(mapping, canonical_key=None, alias_code=None, save=False):
    data = ensure_registry(mapping)
    out = []
    removed = 0
    for cur in data.get("plu_aliases") or []:
        e = normalize_alias(cur)
        if canonical_key and alias_code and e["canonical_key"] == canonical_key and e["alias_code"] == alias_code:
            removed += 1
            continue
        if not canonical_key and alias_code and e["alias_code"] == alias_code:
            removed += 1
            continue
        out.append(e)
    data["plu_aliases"] = out
    if save and hasattr(mapping, "save"):
        mapping.save()
    return removed


def record_provenance(mapping, entity_type, entity_key, field_name, value, source_system,
                      source_ref="", confidence=1.0, actor="", save=False):
    data = ensure_registry(mapping)
    entry = normalize_provenance({
        "entity_type": entity_type, "entity_key": entity_key, "field_name": field_name,
        "value": value, "source_system": source_system, "source_ref": source_ref,
        "confidence": confidence, "updated_at": _now(), "updated_by": actor or "",
        "seen_at": _now(),
    })
    if not entry["entity_key"] or not entry["field_name"] or not entry["source_system"]:
        raise ValueError("entity_key, field_name and source_system are required.")
    prov = data.setdefault("field_provenance", [])
    key = (entry["entity_type"], entry["entity_key"], entry["field_name"],
           entry["source_system"], entry["source_ref"])
    for i, cur in enumerate(prov):
        e = normalize_provenance(cur)
        ckey = (e["entity_type"], e["entity_key"], e["field_name"], e["source_system"], e["source_ref"])
        if ckey == key:
            entry["seen_at"] = e["seen_at"] or entry["seen_at"]
            prov[i] = entry
            break
    else:
        prov.append(entry)
    if save and hasattr(mapping, "save"):
        mapping.save()
    return entry


def import_registry(mapping, source, mode="merge", save=False):
    data = ensure_registry(mapping)
    raw = source if isinstance(source, dict) else {}
    if isinstance(raw.get("registry"), dict):
        raw = raw["registry"]
    if not isinstance(raw.get("categories"), dict):
        raw["categories"] = {}
    # support old browser mapping shape {categories:{...}}
    source_reg = raw
    if "defaults" in source_reg and isinstance(source_reg.get("defaults"), dict):
        for k, v in source_reg["defaults"].items():
            if k in DEFAULT_SETTINGS:
                data[k] = v
    if mode == "replace":
        for cur in (data.get("categories") or {}).values():
            if isinstance(cur, dict):
                cur["active"] = 0
        for cur in (data.get("locations") or {}).values():
            if isinstance(cur, dict):
                cur["active"] = 0
        for cur in data.get("plu_aliases") or []:
            if isinstance(cur, dict):
                cur["active"] = 0
    counts = {"categories": 0, "locations": 0, "plu_aliases": 0, "field_provenance": 0}
    for name, entry in (source_reg.get("categories") or {}).items():
        active = None if mode == "merge" else True
        set_category(mapping, name, entry, active=active)
        counts["categories"] += 1
    loc_src = source_reg.get("locations") or {}
    if isinstance(loc_src, list):
        loc_src = {x.get("db_slug") or x.get("slug"): x for x in loc_src if isinstance(x, dict)}
    for slug, entry in loc_src.items():
        set_location(mapping, slug, entry, active=None if mode == "merge" else True)
        counts["locations"] += 1
    for entry in (source_reg.get("plu_aliases") or source_reg.get("aliases") or []):
        e = normalize_alias(entry)
        if not e["canonical_key"] or not e["alias_code"]:
            continue
        add_alias(mapping, e["canonical_key"], e["alias_code"], alias_kind=e["alias_kind"],
                  label=e["label"], note=e["note"], active=bool(e["active"]))
        counts["plu_aliases"] += 1
    for entry in (source_reg.get("field_provenance") or source_reg.get("provenance") or []):
        e = normalize_provenance(entry)
        if not e["entity_key"] or not e["field_name"] or not e["source_system"]:
            continue
        record_provenance(mapping, e["entity_type"], e["entity_key"], e["field_name"], e["value"],
                          e["source_system"], e["source_ref"], e["confidence"], e["updated_by"])
        counts["field_provenance"] += 1
    if save and hasattr(mapping, "save"):
        mapping.save()
    return counts


def alias_candidates(raw_code, mapping=None):
    """Return explicit registry alias candidates for a raw UPC/PLU code."""
    data = ensure_registry(mapping) if mapping is not None else {}
    aliases = data.get("plu_aliases") or []
    raw = _clean(raw_code)
    if not raw:
        return []
    key = nz.canonical_code(raw)
    out = []
    def add(v):
        c = _clean(v)
        if c and c not in out:
            out.append(c)
    for a in aliases:
        e = normalize_alias(a)
        if not e["active"]:
            continue
        a_key = nz.canonical_code(e["canonical_key"])
        b_key = nz.canonical_code(e["alias_code"])
        hit = (raw in (e["alias_code"], e["canonical_key"]) or key in (a_key, b_key))
        if not hit:
            continue
        add(e["alias_code"])
        add(e["canonical_key"])
        if a_key:
            add(a_key)
        if b_key:
            add(b_key)
        add(e["alias_code"].lstrip("."))
        add(e["canonical_key"].replace("PLU:", ""))
    return out


def location_for(row, mapping):
    data = ensure_registry(mapping) if mapping is not None else {}
    locs = data.get("locations") or {}
    for key in (row.get("source_slug"), row.get("source_db"), row.get("db_slug")):
        k = _clean(key, 120).lower()
        if k and k in locs:
            e = normalize_location({**locs[k], "db_slug": k})
            if e["active"]:
                return e
    return None


def registry_text(snapshot, max_items=60):
    defaults = snapshot.get("defaults", {})
    cats = snapshot.get("categories", {})
    locs = snapshot.get("locations", {})
    aliases = snapshot.get("plu_aliases", [])
    prov = snapshot.get("field_provenance", [])
    lines = [
        "SHARED MAPPING REGISTRY (Barcode Inventory ↔ CoPOS)",
        f"Settings: default_department={defaults.get('default_department')} "
        f"default_vendor={defaults.get('default_vendor')} default_margin={defaults.get('default_margin')} "
        f"default_units={defaults.get('default_units')} target_label={defaults.get('target_label')}",
        f"Categories: {len(cats)} · Locations: {len(locs)} · PLU aliases: {len(aliases)} · Provenance records: {len(prov)}",
    ]
    lines.append("\nCategories (local → CoPOS code / dept / flags):")
    for name in sorted(cats)[:max_items]:
        e = cats[name]
        state = "" if e.get("active", 1) else " [INACTIVE]"
        lines.append(f"  {name:<28} → {e.get('code', ''):<8} {e.get('description', '')[:26]:<26} "
                     f"dept {e.get('department', '')} food {e.get('food', '')} rw {e.get('random_weight', '')} "
                     f"margin {e.get('margin', '')}{state}")
    if len(cats) > max_items:
        lines.append(f"  … {len(cats) - max_items} more")
    lines.append("\nAisle / location map:")
    for slug in sorted(locs):
        e = locs[slug]
        state = "" if e.get("active", 1) else " [INACTIVE]"
        lines.append(f"  {slug:<22} {e.get('db_label', '')[:22]:<22} → dept {e.get('copos_department', '')} "
                     f"location {e.get('copos_location', '')} note {e.get('note', '')}{state}")
    lines.append("\nPLU / alias registry:")
    for a in aliases[:max_items]:
        state = "" if a.get("active", 1) else " [INACTIVE]"
        lines.append(f"  {a.get('canonical_key', ''):<18} ↔ {a.get('alias_code', ''):<16} "
                     f"[{a.get('alias_kind', '')}] {a.get('label', '')[:30]} {a.get('note', '')}{state}")
    if len(aliases) > max_items:
        lines.append(f"  … {len(aliases) - max_items} more")
    lines.append("\nField provenance:")
    for p in prov[:max_items]:
        lines.append(f"  {p.get('entity_type', '')}:{p.get('entity_key', '')} {p.get('field_name', '')}="
                     f"{p.get('value', '')[:24]} ← {p.get('source_system', '')} "
                     f"({p.get('source_ref', '')}) confidence {p.get('confidence', 1):g} "
                     f"at {p.get('updated_at', '')} by {p.get('updated_by', '')}")
    if len(prov) > max_items:
        lines.append(f"  … {len(prov) - max_items} more")
    return "\n".join(lines) + "\n"
