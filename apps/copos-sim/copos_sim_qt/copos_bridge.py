"""Reuse the CoPOS simulator data layer without modifying upstream.

``suiteqt.upstream`` locates ``../copos-sim`` (or COPOS_SIM_REPO / SUITE_ROOT)
and puts it on sys.path; all data logic stays in the shipping ``copos_sim_db``,
``copos_sources`` and ``copos_codec`` modules.  Only the UI layer is new.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from suiteqt.upstream import add_repo, repo_dir  # noqa: E402

COPOS_DIR = add_repo("copos_sim")

import copos_codec as codec  # noqa: E402
import copos_sim_db as simdb  # noqa: E402
import copos_sources as sources  # noqa: E402


def default_app_db_dir() -> str:
    """Sibling barcode-inventory databases folder (via suiteqt.upstream)."""
    try:
        return str(repo_dir("inventory") / "databases")
    except RuntimeError:
        # inventory repo not found — fall back to upstream's sibling/BARCODE_DB_DIR rule
        return sources.default_app_db_dir()


__all__ = ["COPOS_DIR", "codec", "simdb", "sources", "default_app_db_dir"]
