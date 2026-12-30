"""Launch the sibling Barcode Inventory desktop app from Spoilage Tracker.

Used by the unknown-product scan dialog's **Open Barcode Inventory** button so
the scanned UPC opens directly in the manual add-product dialog.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

UNKNOWN_PRODUCT_MESSAGE = (
    "This product isn't in the database, please add this item with the "
    "Barcode Inventory App. Make sure you're in the right aisle/database "
    "when adding new items."
)

BASE_DIR = Path(__file__).resolve().parent


def default_inventory_app_path() -> Path | None:
    env = os.environ.get("INVENTORY_APP")
    if env:
        path = Path(env).expanduser()
        return path if path.is_file() else None
    folder = os.environ.get("INVENTORY_DIR")
    candidates = []
    if folder:
        base = Path(folder).expanduser()
        candidates += [base / "scanner_app.py", base / "barcode-inventory" / "scanner_app.py"]
    candidates.append(BASE_DIR.parent / "barcode-inventory" / "scanner_app.py")
    for path in candidates:
        if path.is_file():
            return path
    return None


def launch_inventory_add(upc: str, app_path=None, popen=None) -> tuple[bool, str]:
    """Open Barcode Inventory on the manual add-product dialog prefilled with upc."""
    code = str(upc or "").strip()
    if not code or not code.isdigit():
        return False, f"Invalid UPC/EAN: {upc!r}"
    path = Path(app_path).expanduser() if app_path else default_inventory_app_path()
    if path is None or not Path(path).is_file():
        return False, ("Barcode Inventory app not found (looked for sibling "
                       "barcode-inventory/scanner_app.py; set INVENTORY_APP to override)")
    args = [sys.executable, str(path), "--add-upc", code]
    try:
        launcher = popen or subprocess.Popen
        launcher(args, cwd=str(Path(path).parent), start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL)
        return True, f"opened Barcode Inventory add-product for {code}"
    except Exception as exc:
        return False, str(exc)
