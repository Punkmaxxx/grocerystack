#!/usr/bin/env python3
"""Offline cleanliness audit for the GrocerStack monorepo.

Fails (exit 1) if any personal identifier, store-specific value, database
file, secret/config file or deployment ID is found under the snapshot tree.
Run directly or via scripts/sync_from_upstream.py (which calls it after every
sync). Rules live in scripts/sync_rules.json -> "audit".
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parent / "sync_rules.json"
REPO_ROOT = Path(__file__).resolve().parent.parent

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def load_rules(path: Path = RULES_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _email_allowed(addr: str, allow_regex: list[str]) -> bool:
    for pattern in allow_regex:
        if "@" in pattern and pattern.startswith("@"):
            if re.search(pattern, addr, re.I):
                return True
        else:
            if re.search(pattern, addr, re.I):
                return True
    return False


def audit_tree(root: Path, rules: dict) -> list[tuple[str, int | None, str]]:
    """Return a list of (relative_path, line_no_or_None, message) violations."""
    audit = rules.get("audit", {})
    forbidden_text = [re.compile(p, re.I) for p in audit.get("forbidden_text", [])]
    forbidden_names = set(audit.get("forbidden_names", []))
    forbidden_suffixes = [s.lower() for s in audit.get("forbidden_suffixes", [])]
    forbidden_dirs = set(audit.get("forbidden_dirs", []))
    allow_binary = set(audit.get("allow_binary_exact", []))
    email_allow = list(audit.get("email_allow_regex", []))
    skip_paths = list(audit.get("audit_skip_paths", []))
    # "apps/<repo>/<path>" prefixes are accepted for the allow lists.
    def allow_match(rel: str, candidates: set[str]) -> bool:
        parts = rel.split("/")
        if len(parts) >= 3 and parts[0] == "apps":
            rel_in_app = "/".join(parts[2:])
            return rel in candidates or rel_in_app in candidates
        return rel in candidates

    violations: list[tuple[str, int | None, str]] = []
    if not root.exists():
        return [(".", None, f"audit root missing: {root}")]

    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        if rel_dir == ".":
            rel_dir = ""
        # Skip the repo's own .git metadata and Python caches (git-ignored).
        for d in (".git", "__pycache__"):
            if d in dirnames:
                dirnames.remove(d)
        for d in list(dirnames):
            full_rel = f"{rel_dir}/{d}" if rel_dir else d
            if d in forbidden_dirs:
                violations.append((full_rel + "/", None, f"forbidden directory '{d}' present"))
                dirnames.remove(d)
        for fname in filenames:
            full_path = Path(dirpath) / fname
            rel = full_path.relative_to(root).as_posix()
            if rel in skip_paths or any(rel.startswith(p) for p in skip_paths if p.endswith("/")):
                continue
            if fname in forbidden_names:
                violations.append((rel, None, f"forbidden file name '{fname}' present"))
                continue
            lower = fname.lower()
            if any(lower.endswith(suf) for suf in forbidden_suffixes):
                violations.append((rel, None, f"forbidden data file suffix '{fname}' present"))
                continue
            try:
                data = full_path.read_bytes()
            except OSError as exc:
                violations.append((rel, None, f"unreadable: {exc}"))
                continue
            if _is_binary(data):
                if lower.endswith((".db", ".sqlite", ".sqlite3")) and not allow_match(rel, allow_binary):
                    violations.append((rel, None, "binary database file present"))
                continue
            text = data.decode("utf-8", "errors=ignore")
            for i, line in enumerate(text.splitlines(), start=1):
                for pat in forbidden_text:
                    m = pat.search(line)
                    if m:
                        violations.append((rel, i, f"forbidden text /{pat.pattern}/ -> '{m.group(0)}'"))
                for addr in EMAIL_RE.findall(line):
                    if not _email_allowed(addr, email_allow):
                        violations.append((rel, i, f"non-placeholder email '{addr}'"))
    return violations


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(REPO_ROOT), help="tree to audit (default: repo root)")
    ap.add_argument("--rules", default=str(RULES_PATH), help="sync_rules.json path")
    ap.add_argument("--quiet", action="store_true", help="print only the summary line")
    args = ap.parse_args(argv)

    rules = load_rules(Path(args.rules))
    root = Path(args.root).resolve()
    violations = audit_tree(root, rules)

    # De-duplicate and group by file for a compact report.
    if violations:
        print(f"AUDIT FAILED: {len(violations)} violation(s) under {root}")
        if not args.quiet:
            seen = set()
            for rel, line, msg in violations:
                key = (rel, line, msg)
                if key in seen:
                    continue
                seen.add(key)
                loc = f"{rel}:{line}" if line else rel
                print(f"  {loc}: {msg}")
        return 1
    print(f"AUDIT OK: no personal identifiers, store data or database files found ({root})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
