"""Thin logic bridge between the PySide6 CoPOS Bridge UI and upstream modules.

Everything data-related lives in the untouched upstream ``copos-bridge`` repo
(``translator``, ``store``, ``backups``, ``copos_formats``, ``normalize`` and the
optional local ``copos_amend``).  This module only resolves/imports those
modules read-only and adds the small helpers the UI needs:

* optional per-category export overrides (vendor / cost / price) layered on top
  of the upstream row builder — when no override is present the upstream
  ``translator.export_files`` runs unchanged (byte-for-byte parity),
* SQLite-backup based demo copies into the app's git-ignored ``data/`` dir,
* small formatting / bool-var adapters shared by the tabs.

No network calls are made anywhere.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import sqlite3
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent            # copos_bridge_qt package
REPO = HERE.parent                                # copos-bridge repo root

for _p in (str(REPO), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from suiteqt.upstream import add_repo  # noqa: E402

UPSTREAM = add_repo("copos_bridge", override=os.environ.get("COPOS_BRIDGE_REPO") or None)

try:  # upstream copies the flat module layout in one folder
    import backups as bk
    import copos_formats as fmt
    import daily_movement as dm
    import daily_close as dc
    import sell_by as sbr
    import count_reconcile as cr
    import price_sync as ps
    import mapping_registry as mr
    import dq_inbox as dq
    import ops_ledger as ol
    import scenario_lab as sl
    import replenishment as rp
    import analytics as an
    import normalize as nz
    import translator as tr
    from store import BridgeStore
except Exception as exc:  # pragma: no cover - environment error path
    raise RuntimeError(
        f"Could not import upstream copos-bridge modules from {UPSTREAM}: {exc}"
    ) from exc

# ``copos_amend.py`` is local WIP upstream; import optionally so the app (and
# the other two tabs) still start when it is absent.
AMEND = None
AMEND_ERROR = ""
try:
    import copos_amend as _amend_module
    AMEND = _amend_module
except Exception as exc:  # pragma: no cover - exercised via monkeypatch in tests
    AMEND_ERROR = str(exc)

DATA_DIR = REPO / "data"


# ---------------------------------------------------------------------------
# Small formatters / adapters
# ---------------------------------------------------------------------------
def nz_yn(value, default: str = "N") -> str:
    """Upstream-compatible Y/N coercion (see bridge_app.nz_yn)."""
    s = str(value or "").strip().lower()
    if s in ("y", "yes", "true", "1"):
        return "Y"
    if s in ("n", "no", "false", "0"):
        return "N"
    return default


def fmt_price(value) -> str:
    if value is None or value == "":
        return ""
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def parse_opt_float(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def stored_row_to_item(row) -> dict:
    d = dict(row)
    raw = d.get("raw_json") or ""
    if raw:
        try:
            d["raw"] = json.loads(raw)
        except ValueError:
            pass
    return d


class CheckVar:
    """Expose upstream's ``BooleanVar``-style ``get()``/``set()`` over a QCheckBox."""

    def __init__(self, checkbox):
        self._checkbox = checkbox

    def get(self) -> bool:
        return bool(self._checkbox.isChecked())

    def set(self, value) -> None:
        self._checkbox.setChecked(bool(value))


# ---------------------------------------------------------------------------
# Optional per-category export overrides (vendor / cost / price)
# ---------------------------------------------------------------------------
def category_overrides(mapping) -> dict[str, dict]:
    """Non-empty per-category overrides stored in the mapping JSON.

    Keys are the optional ``vendor``, ``cost`` and ``price`` fields on a
    mapping entry; upstream ignores unknown keys, so the mapping stays valid.
    """
    out: dict[str, dict] = {}
    for name, entry in (mapping.data.get("categories") or {}).items():
        if not isinstance(entry, dict):
            continue
        vendor = str(entry.get("vendor") or "").strip()
        cost = parse_opt_float(entry.get("cost"))
        price = parse_opt_float(entry.get("price"))
        if vendor or cost is not None or price is not None:
            out[name] = {"vendor": vendor, "cost": cost, "price": price}
    return out


def _overrides_by_code(mapping, overrides: dict) -> dict[str, dict]:
    by_code: dict[str, dict] = {}
    for name in overrides:
        entry = mapping.data["categories"].get(name) or {}
        code = str(entry.get("code") or "").strip().upper()
        if code:
            by_code[code] = overrides[name]
    return by_code


def apply_export_overrides(built: dict, mapping, overrides: dict) -> dict:
    """Apply category vendor/cost/price overrides to built export rows in place."""
    by_code = _overrides_by_code(mapping, overrides)
    if not by_code:
        return built
    pricing_by_code = {str(r.get("code") or ""): r
                       for r in (built.get("pricing") or [])}
    for row in built.get("items") or []:
        ov = by_code.get(str(row.get("category_code") or "").strip().upper())
        if not ov:
            continue
        if ov["vendor"]:
            row["vendor_code"] = ov["vendor"]
        if ov["cost"] is not None:
            row["unit_cost"] = f"{ov['cost']:.2f}"
        if ov["price"] is not None:
            row["unit_srp"] = f"{ov['price']:.2f}"
        code = str(row.get("code") or "")
        price_row = pricing_by_code.get(code)
        if price_row is None and (ov["cost"] is not None or ov["price"] is not None):
            price_row = {"code": code, "description": row.get("description", ""),
                         "unit_cost": "", "unit_srp": "", "qty_case": "",
                         "case_cost": "", "case_retail": ""}
            built.setdefault("pricing", []).append(price_row)
            pricing_by_code[code] = price_row
        if price_row is not None:
            if ov["cost"] is not None:
                price_row["unit_cost"] = f"{ov['cost']:.2f}"
            if ov["price"] is not None:
                price_row["unit_srp"] = f"{ov['price']:.2f}"
    return built


def export_files(barcode_dir: str, mapping_path: str | None, out_dir: str,
                 *, catalog: dict | None = None, mapping=None, prefix: str = "001",
                 write_pricing: bool = True) -> dict:
    """Write ITMCAT.TXT / ITEMS###.TXT / IPTMP###.TXT + manifest.json.

    Without category overrides this is the upstream ``translator.export_files``
    call verbatim.  With overrides the same row builder + codecs + manifest
    layout are used, applied to the overridden rows.
    """
    mapping = mapping or tr.MappingConfig(mapping_path)
    overrides = category_overrides(mapping)
    if not overrides or not _overrides_by_code(mapping, overrides):
        return tr.export_files(barcode_dir, mapping_path, out_dir, catalog=catalog,
                               mapping=mapping, prefix=prefix, write_pricing=write_pricing)
    if catalog is None:
        catalog = tr.load_local_catalog(barcode_dir)
    built = tr.build_export_rows(mapping, catalog)
    apply_export_overrides(built, mapping, overrides)
    os.makedirs(out_dir, exist_ok=True)
    prefix = re.sub(r"[^A-Za-z0-9]", "", str(prefix or "001")) or "001"
    files = {}
    cat_path = os.path.join(out_dir, "ITMCAT.TXT")
    fmt.write_table_file(cat_path, fmt.CATEGORY_COLUMNS, built["categories"],
                         preamble=fmt.category_preamble())
    files["categories"] = cat_path
    items_path = os.path.join(out_dir, f"ITEMS{prefix}.TXT")
    fmt.write_table_file(items_path, fmt.ITEM_COLUMNS, built["items"],
                         preamble=fmt.item_preamble())
    files["items"] = items_path
    if write_pricing and built["pricing"]:
        price_path = os.path.join(out_dir, f"IPTMP{prefix}.TXT")
        fmt.write_table_file(price_path, fmt.PRICING_COLUMNS, built["pricing"],
                             preamble=fmt.pricing_preamble())
        files["pricing"] = price_path
    mapping.save()
    manifest = {
        "generated_at": tr.now_iso() if hasattr(tr, "now_iso") else "",
        "barcode_dir": os.path.abspath(barcode_dir),
        "mapping_file": os.path.abspath(mapping.path) if mapping.path else "",
        "files": files,
        "summary": built["summary"],
        "warnings": [w for w in built["warnings"] if w["level"] == "warn"],
        "notes": [w for w in built["warnings"] if w["level"] != "warn"],
    }
    manifest_path = os.path.join(out_dir, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
        fh.write("\n")
    manifest["manifest_path"] = manifest_path
    return manifest


# ---------------------------------------------------------------------------
# Upstream path shortcuts (read-only) + demo copies into data/
# ---------------------------------------------------------------------------
def sim_db_path() -> str:
    """Upstream simulator CoPOS SQLite database (read-only source)."""
    return tr.default_sim_db_path()


def default_barcode_databases_dir() -> str:
    """Upstream barcode-inventory databases folder when present, else demo copy."""
    candidate = Path(UPSTREAM).parent / "barcode-inventory" / "databases"
    if candidate.is_dir():
        return str(candidate)
    return str(DATA_DIR / "demo-databases")


def copy_sqlite_backup(src: str, dest: str) -> str:
    """Copy a SQLite database with the online backup API (source opened read-only)."""
    src = os.path.abspath(str(src))
    dest = os.path.abspath(str(dest))
    if src == dest:
        return dest
    if not os.path.isfile(src):
        raise FileNotFoundError(f"SQLite source not found: {src}")
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    uri = "file:" + urllib.parse.quote(src) + "?mode=ro"
    src_conn = sqlite3.connect(uri, uri=True)
    try:
        dst_conn = sqlite3.connect(dest)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
    finally:
        src_conn.close()
    return dest


def prepare_demo_databases(dest_dir: str, source_dir: str | None = None) -> int:
    """Copy every top-level ``*.db`` from a barcode-inventory databases folder.

    Sources are read via SQLite backup only (never modified).  Returns the
    number of databases copied.
    """
    source = os.path.abspath(str(source_dir or tr.default_barcode_dir()))
    dest = os.path.abspath(str(dest_dir))
    if not os.path.isdir(source):
        return 0
    os.makedirs(dest, exist_ok=True)
    copied = 0
    for path in sorted(glob.glob(os.path.join(source, "*.db"))):
        target = os.path.join(dest, os.path.basename(path))
        if os.path.abspath(target) == os.path.abspath(path):
            continue
        try:
            copy_sqlite_backup(path, target)
            copied += 1
        except (sqlite3.Error, OSError):
            continue
    order = os.path.join(source, "order.json")
    if os.path.isfile(order):
        try:
            shutil.copyfile(order, os.path.join(dest, "order.json"))
        except OSError:
            pass
    return copied


def prepare_demo_mapping(dest_path: str, source_path: str | None = None) -> bool:
    """Seed the mapping JSON from upstream mapping (or the tracked example)."""
    if source_path:
        source = source_path
    else:
        source = tr.default_mapping_path()
        if not os.path.isfile(source):
            source = os.path.join(UPSTREAM, "copos-mapping.example.json")
    if not os.path.isfile(source):
        return False
    dest = os.path.abspath(str(dest_path))
    if os.path.abspath(source) == dest:
        return True
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    try:
        shutil.copyfile(source, dest)
    except OSError:
        return False
    return True


def prepare_demo_copos_db(dest_path: str, source_path: str | None = None) -> bool:
    """Copy the upstream simulator CoPOS SQLite database for the Amend tab demo."""
    source = source_path or tr.default_sim_db_path()
    if not os.path.isfile(source):
        return False
    if os.path.abspath(source) == os.path.abspath(str(dest_path)):
        return True
    try:
        copy_sqlite_backup(source, dest_path)
    except (sqlite3.Error, OSError):
        return False
    return True


__all__ = [
    "UPSTREAM", "AMEND", "AMEND_ERROR", "DATA_DIR", "bk", "fmt", "nz", "tr", "BridgeStore",
    "an",
    "nz_yn", "fmt_price", "parse_opt_float", "stored_row_to_item", "CheckVar",
    "category_overrides", "apply_export_overrides", "export_files",
    "sim_db_path", "default_barcode_databases_dir", "copy_sqlite_backup",
    "prepare_demo_databases", "prepare_demo_mapping", "prepare_demo_copos_db",
]
