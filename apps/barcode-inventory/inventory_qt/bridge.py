"""Upstream data-layer bridge for the PySide6 Barcode Inventory port.

Reuses the unchanged pure-Python modules from the sibling ``barcode-inventory``
repo (``inventory_db``, ``data_quality``, ``spoilage_bridge``, ``workflow_client``,
``cloud_sync``) without importing any Tk UI modules.  Paths are resolved through
:mod:`suiteqt.upstream` so the repo can live beside ``pyside6-conversion`` or be
pointed at with ``INVENTORY_REPO`` / ``SUITE_ROOT``.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent  # barcode-inventory repo root

if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from suiteqt.upstream import add_repo  # noqa: E402

UPSTREAM_DIR = add_repo("inventory")

import cloud_agent  # noqa: E402
import cloud_sync  # noqa: E402
import data_quality as dq  # noqa: E402
import inventory_db as idb  # noqa: E402
import spoilage_bridge  # noqa: E402
import workflow_client  # noqa: E402

__all__ = [
    "HERE", "REPO", "UPSTREAM_DIR", "dq", "idb", "spoilage_bridge",
    "cloud_sync", "cloud_agent", "workflow_client",
]
