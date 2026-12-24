"""Locate + import the unchanged upstream Grocery Suite repos (data layer).

The ports reuse upstream Python modules (databases, translations, CoPOS logic)
read-only while the original repos are untouched.  Resolution order for a repo:

1. explicit ``override`` path (CLI flag / test fixture)
2. environment variable (INVENTORY_REPO, SPOILAGE_REPO, COPOS_SIM_REPO,
   COPOS_BRIDGE_REPO)
3. sibling directory next to this repo (in its parent directory):
   ``barcode-inventory``, ``spoilage-tracker``, ``copos-sim``, ``copos-bridge``

Set ``SUITE_ROOT`` to point the sibling lookup elsewhere.
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

REPO_DIRS = {
    "inventory": "barcode-inventory",
    "spoilage": "spoilage-tracker",
    "copos_sim": "copos-sim",
    "copos_bridge": "copos-bridge",
}
ENV_VARS = {
    "inventory": "INVENTORY_REPO",
    "spoilage": "SPOILAGE_REPO",
    "copos_sim": "COPOS_SIM_REPO",
    "copos_bridge": "COPOS_BRIDGE_REPO",
}


def suite_root() -> Path:
    """Directory containing the suite's sibling repos."""
    env = os.environ.get("SUITE_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    # .../<repo>/suiteqt/upstream.py -> .../<parent containing the suite repos>
    return Path(__file__).resolve().parent.parent.parent


def repo_dir(name: str, override: str | Path | None = None) -> Path:
    """Resolve an upstream repo folder (does not modify sys.path)."""
    if name not in REPO_DIRS:
        raise KeyError(f"unknown upstream repo key: {name}")
    if override:
        path = Path(override).expanduser().resolve()
    elif os.environ.get(ENV_VARS[name]):
        path = Path(os.environ[ENV_VARS[name]]).expanduser().resolve()
    else:
        path = suite_root() / REPO_DIRS[name]
    if not path.is_dir():
        raise RuntimeError(
            f"Upstream repo '{REPO_DIRS[name]}' not found at {path}. "
            f"Place it beside this repo, set {ENV_VARS[name]}, or pass the repo path.")
    return path


def add_repo(name: str, override: str | Path | None = None) -> Path:
    """Put an upstream repo first on sys.path so its modules import directly."""
    path = repo_dir(name, override)
    s = str(path)
    if s in sys.path:
        sys.path.remove(s)
    sys.path.insert(0, s)
    return path


def import_from(name: str, module: str, override: str | Path | None = None):
    """Import ``module`` from upstream repo ``name``."""
    add_repo(name, override)
    try:
        return importlib.import_module(module)
    except ImportError as exc:  # pragma: no cover - environment error path
        raise RuntimeError(
            f"Could not import upstream module '{module}' from repo '{REPO_DIRS[name]}': {exc}"
        ) from exc


__all__ = ["REPO_DIRS", "ENV_VARS", "suite_root", "repo_dir", "add_repo", "import_from"]
