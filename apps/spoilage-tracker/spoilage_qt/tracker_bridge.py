"""Reuse the real spoilage-tracker data layer without modifying upstream.

``suiteqt.upstream`` locates ``../spoilage-tracker`` (or SPOILAGE_REPO /
SUITE_ROOT) and puts it on sys.path; all data logic stays in the shipping
``spoilage_db`` + ``inventory_parity`` modules (email/sync helpers are imported
here too and only called when explicitly configured).
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from suiteqt.upstream import add_repo  # noqa: E402

TRACKER_DIR = add_repo("spoilage")

import inventory_parity as ip  # noqa: E402
import spoilage_db as sd  # noqa: E402
import spoilage_mail as sm  # noqa: E402
import spoilage_sync as ss  # noqa: E402
import workflow_client as wc  # noqa: E402

__all__ = ["TRACKER_DIR", "sd", "ip", "sm", "ss", "wc"]
