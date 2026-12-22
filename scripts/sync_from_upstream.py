#!/usr/bin/env python3
"""One-way sync: individual upstream repos -> sanitized snapshots in apps/.

The four GitHub repos configured in scripts/sync_rules.json (barcode-inventory,
spoilage-tracker, copos-sim, copos-bridge) remain the source of truth and can be
developed independently. This script copies their *tracked* files at the
upstream HEAD commit (reproducible; uncommitted work-in-progress edits and
untracked files are NOT included unless you pass --worktree), applies the
exclusion + redaction rules from scripts/sync_rules.json, replaces per-file
overrides (templates/), injects the shared LICENSE into each snapshot, records
upstream commits in upstream.lock.json, and finally runs scripts/audit_clean.py.

It only ever writes inside the configured apps/<dest> directories and the two
metadata files at the repo root. Run it after pulling/committing upstream work.

Usage:
  python3 scripts/sync_from_upstream.py            # sync from upstream HEAD + audit
  python3 scripts/sync_from_upstream.py --check    # dry-run: report drift only
  python3 scripts/sync_from_upstream.py --worktree # include uncommitted working-tree edits
  python3 scripts/sync_from_upstream.py --no-audit
  python3 scripts/sync_from_upstream.py --source-root /path/to/repos/containing/the/upstreams
"""
from __future__ import annotations

import argparse
import datetime as _dt
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
RULES_PATH = HERE / "sync_rules.json"
LOCK_PATH = REPO_ROOT / "upstream.lock.json"
MANIFEST_PATH = REPO_ROOT / ".sync-manifest.json"


def load_rules(path: Path = RULES_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def git_info(src: Path) -> dict:
    """Return commit/head/dirty info for an upstream git worktree."""
    def run(args: list[str]) -> str:
        return subprocess.run(
            ["git", "-C", str(src)] + args,
            capture_output=True, text=True, check=False,
        ).stdout.strip()

    commit = run(["rev-parse", "HEAD"]) or "unknown"
    branch = run(["rev-parse", "--abbrev-ref", "HEAD"]) or "unknown"
    status = run(["status", "--porcelain"])
    dirty_files = [line for line in status.splitlines() if line.strip()]
    tracked_out = subprocess.run(
        ["git", "-C", str(src), "ls-files", "-z"],
        capture_output=True, check=False,
    ).stdout.decode("utf-8", "surrogateescape")
    tracked = [f for f in tracked_out.split("\0") if f]
    return {"commit": commit, "branch": branch, "dirty": bool(dirty_files),
            "dirty_count": len(dirty_files), "tracked": tracked}


def read_blob(src: Path, commit: str, rel: str) -> bytes:
    """Read a tracked file's content at the given commit (binary-safe)."""
    res = subprocess.run(
        ["git", "-C", str(src), "show", f"{commit}:{rel}"],
        capture_output=True, check=False,
    )
    if res.returncode != 0:
        raise FileNotFoundError(res.stderr.decode("utf-8", "replace").strip())
    return res.stdout


def is_excluded(rel: str, rules: dict) -> bool:
    """rel is a POSIX path relative to the upstream repo root."""
    if rel in set(rules.get("exclude_exact", [])):
        return True
    name = rel.rsplit("/", 1)[-1]
    parts = rel.split("/")
    if name in set(rules.get("exclude_names", [])):
        return True
    if any(part in set(rules.get("exclude_names", [])) for part in parts[:-1]):
        return True
    lower = name.lower()
    for suf in rules.get("exclude_suffixes", []):
        if lower.endswith(suf.lower()):
            return True
    # .xlsx files are excluded unless explicitly allow-listed for tests.
    if lower.endswith(".xlsx") and rel not in set(rules.get("allow_binary_exact", [])):
        return True
    for pattern in rules.get("exclude_globs", []):
        if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern):
            return True
    return False


def apply_redactions(text: str, rules: dict, counts: dict) -> str:
    for pattern, replacement in rules.get("redactions", []):
        text, n = re.subn(pattern, replacement, text)
        if n:
            counts[pattern] = counts.get(pattern, 0) + n
    return text


def git_run(src: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(src)] + args, capture_output=True, check=False)


def changed_paths(src: Path, commit: str) -> list[str]:
    """Paths touched by a commit (add/modify/delete/rename), repo-relative."""
    out = git_run(src, ["diff-tree", "-r", "--no-commit-id", "--name-status", "-z", commit]).stdout
    toks = out.split(b"\0")
    paths, i = [], 0
    while i < len(toks):
        status = toks[i].decode("utf-8", "replace")
        i += 1
        if not status:
            continue
        if i >= len(toks):
            break
        paths.append(toks[i].decode("utf-8", "surrogateescape"))
        i += 1
        if status[:1] in ("R", "C") and i < len(toks):
            paths.append(toks[i].decode("utf-8", "surrogateescape"))
            i += 1
    return sorted(set(p for p in paths if p))


def sanitize_payload(data: bytes, rel: str, rel_key: str, rules: dict,
                     allow_binary: set, counts: dict) -> bytes | None:
    """Sanitize one file payload; None means an unlisted binary (skip it)."""
    if b"\x00" in data[:8192]:
        if rel not in allow_binary and rel_key not in allow_binary:
            return None
        return data
    text = data.decode("utf-8", "surrogateescape")
    text = apply_redactions(text, rules, counts)
    return text.encode("utf-8", "surrogateescape")


def build_payloads(src: Path, rules: dict, src_name: str,
                   worktree: bool = False) -> tuple[dict[str, bytes], dict]:
    """Compute the sanitized destination payload {rel_to_dest: bytes}."""
    excluded = []
    payload: dict[str, bytes] = {}
    redaction_counts: dict[str, int] = {}
    info = git_info(src)
    allow_binary = set(rules.get("allow_binary_exact", []))
    overrides = rules.get("file_overrides", {})
    inject = rules.get("inject_files", [])

    for rel in sorted(info["tracked"]):
        if is_excluded(rel, rules):
            excluded.append(rel)
            continue
        rel_key = f"{src_name}/{rel}"
        if rel in overrides:
            override_path = REPO_ROOT / overrides[rel]
            data = override_path.read_bytes()
        elif worktree:
            full = src / rel
            if not full.is_file():
                # Tracked file deleted in the working tree (uncommitted delete).
                excluded.append(rel + " (missing on disk)")
                continue
            data = full.read_bytes()
        else:
            try:
                data = read_blob(src, info["commit"], rel)
            except FileNotFoundError:
                excluded.append(rel + " (missing at HEAD)")
                continue
        sanitized = sanitize_payload(data, rel, rel_key, rules, allow_binary, redaction_counts)
        if sanitized is None:
            excluded.append(rel + " (unlisted binary)")
            continue
        payload[rel] = sanitized

    # Optional: remove specific upstream commits from this snapshot (rules ->
    # strip_changes), e.g. to keep POS-integration features out of Groceryslim.
    # Each commit's diff is reverse-applied with a 3-way merge in a throwaway
    # clone of upstream HEAD, so later commits touching the same files are
    # preserved. Paths that conflict need a pre-resolved replacement file in
    # the entry's "resolutions" map; excluded files and file_overrides are
    # skipped. Honours BUT does not replace --worktree snapshots of the tree.
    strip_log = []
    strip_entries = rules.get("strip_changes", {}).get(src_name, [])
    if strip_entries:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "repo"
            clone = subprocess.run(
                ["git", "clone", "-q", "--shared", "--no-checkout", str(src), str(tmp)],
                capture_output=True, check=False,
            )
            if clone.returncode != 0 or subprocess.run(
                ["git", "-C", str(tmp), "checkout", "-q", "HEAD"], capture_output=True, check=False
            ).returncode != 0:
                print(f"ERROR: temp clone failed for {src_name}: "
                      f"{clone.stderr.decode('utf-8', 'replace').strip()}", file=sys.stderr)
                raise SystemExit(2)
            for entry in strip_entries:
                ref = entry["commit"]
                full_proc = git_run(src, ["rev-parse", ref])
                parent_proc = git_run(src, ["rev-parse", f"{ref}^"])
                if full_proc.returncode != 0 or parent_proc.returncode != 0:
                    print(f"ERROR: cannot resolve strip commit {ref} in {src_name}", file=sys.stderr)
                    raise SystemExit(2)
                full = full_proc.stdout.decode().strip()
                subject = git_run(src, ["show", "-s", "--format=%s", full]).stdout.decode("utf-8", "replace").strip()
                patch = git_run(src, ["show", full, "--format="]).stdout
                # Skip files that are excluded from the snapshot (e.g. CoPOS-only
                # modules) or replaced by an override: otherwise a later upstream
                # edit to one of them makes `git apply` abort the whole revert.
                touched = git_run(
                    src, ["diff-tree", "--no-commit-id", "--name-only", "-r", full]
                ).stdout.decode("utf-8", "surrogateescape").splitlines()
                apply_cmd = ["git", "-C", str(tmp), "apply", "-R", "--3way"]
                for touched_rel in touched:
                    if is_excluded(touched_rel, rules) or touched_rel in overrides:
                        apply_cmd.append(f"--exclude={touched_rel}")
                subprocess.run(apply_cmd, input=patch, capture_output=True, check=False)
                status_raw = subprocess.run(
                    ["git", "-C", str(tmp), "status", "--porcelain", "-z"],
                    capture_output=True, check=False,
                ).stdout.decode("utf-8", "surrogateescape")
                resolutions = entry.get("resolutions", {})
                reverted, dropped, missing = [], [], []
                for item in status_raw.split("\0"):
                    if len(item) < 4:
                        continue
                    code, rel = item[:2], item[3:]
                    if is_excluded(rel, rules) or rel in overrides:
                        continue
                    if "U" in code:
                        res_src = resolutions.get(rel)
                        if not res_src:
                            missing.append(rel)
                            continue
                        data = (REPO_ROOT / res_src).read_bytes()
                    elif "D" in code:
                        payload.pop(rel, None)
                        dropped.append(rel)
                        continue
                    else:
                        full_path = tmp / rel
                        if not full_path.is_file():
                            payload.pop(rel, None)
                            dropped.append(rel)
                            continue
                        data = full_path.read_bytes()
                    rel_key = f"{src_name}/{rel}"
                    sanitized = sanitize_payload(data, rel, rel_key, rules, allow_binary, redaction_counts)
                    if sanitized is None:
                        payload.pop(rel, None)
                        dropped.append(rel)
                    else:
                        payload[rel] = sanitized
                        reverted.append(rel)
                if missing:
                    print(f"ERROR: strip commit {ref} has conflicts without resolutions for "
                          f"{src_name}: {sorted(set(missing))}", file=sys.stderr)
                    raise SystemExit(2)
                strip_log.append({
                    "commit": full[:10],
                    "subject": subject,
                    "reason": entry.get("reason", ""),
                    "mode": "reverse-3way",
                    "paths_reverted": sorted(set(reverted)),
                    "paths_dropped": sorted(set(dropped)),
                })

    # Files that belong to every snapshot (e.g. the root LICENSE). An upstream
    # tracked file of the same name always wins.
    for entry in inject:
        src_rel = entry.get("src", "LICENSE")
        dest_rel = entry.get("dest", src_rel)
        src_file = REPO_ROOT / src_rel
        if not src_file.is_file():
            print(f"ERROR: inject file missing: {src_file}", file=sys.stderr)
            raise SystemExit(2)
        if dest_rel not in payload:
            payload[dest_rel] = src_file.read_bytes()

    info_out = {
        "commit": info["commit"],
        "branch": info["branch"],
        "dirty": info["dirty"],
        "dirty_files": info["dirty_count"],
        "tracked_files": len(info["tracked"]),
        "synced_files": len(payload),
        "excluded_files": len(excluded),
        "snapshot_source": "worktree" if worktree else "head",
        "stripped_changes": strip_log,
        # Index + hit count only: raw rule patterns are intentionally not stored
        # in upstream.lock.json (they name the very identifiers being hidden).
        "redactions": {
            "rule_hits": [
                {"index": i, "count": n} for i, n in enumerate(redaction_counts.values())
            ],
            "total": sum(redaction_counts.values()),
        },
    }
    return payload, info_out


def load_manifest() -> dict:
    if MANIFEST_PATH.is_file():
        try:
            return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return {}


def prune_empty_dirs(root: Path, start: Path) -> None:
    cur = start
    while cur != root and cur.is_dir():
        try:
            next(cur.iterdir())
            break
        except StopIteration:
            cur.rmdir()
            cur = cur.parent


def sync(check: bool = False, source_root: Path | None = None,
         worktree: bool = False) -> int:
    rules = load_rules()
    manifest = load_manifest()
    lock_old = {}
    if LOCK_PATH.is_file():
        try:
            lock_old = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            lock_old = {}
    lock_upstreams = {}
    drift: list[str] = []
    new_manifest: dict[str, list[str]] = {}

    for name, cfg in rules.get("upstreams", {}).items():
        src = Path(cfg["source"])
        if source_root is not None:
            src = source_root / name
        else:
            src = (REPO_ROOT / cfg["source"]).resolve()
        if not src.is_dir():
            print(f"ERROR: upstream source not found for {name}: {src}", file=sys.stderr)
            return 2
        dest_rel = cfg["dest"]
        dest = (REPO_ROOT / dest_rel).resolve()
        if REPO_ROOT not in dest.parents:
            print(f"ERROR: destination escapes repo: {dest_rel}", file=sys.stderr)
            return 2

        payload, info = build_payloads(src, rules, name, worktree=worktree)
        info["source"] = cfg["source"]
        info["dest"] = dest_rel
        lock_upstreams[name] = info
        new_manifest[name] = sorted(payload.keys())

        if check:
            for rel, data in payload.items():
                p = dest / rel
                if not p.is_file():
                    drift.append(f"missing: {dest_rel}/{rel}")
                elif p.read_bytes() != data:
                    drift.append(f"differs: {dest_rel}/{rel}")
            for rel in manifest.get(name, []):
                if rel not in payload and (dest / rel).is_file():
                    drift.append(f"stale: {dest_rel}/{rel}")
            continue

        dest.mkdir(parents=True, exist_ok=True)
        for rel, data in sorted(payload.items()):
            p = dest / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.is_file() or p.read_bytes() != data:
                p.write_bytes(data)
        # Remove files that were previously managed by sync but are gone upstream now.
        for rel in manifest.get(name, []):
            if rel not in payload:
                p = dest / rel
                if p.is_file():
                    p.unlink()
                    prune_empty_dirs(dest, p.parent)
        print(f"synced {name}: {len(payload)} files, {info['excluded_files']} excluded, "
              f"commit {info['commit'][:10]}{' (dirty)' if info['dirty'] else ''}")

    if check:
        if drift:
            print(f"DRIFT: {len(drift)} file(s) out of date:")
            for d in drift[:60]:
                print("  " + d)
            if len(drift) > 60:
                print(f"  ... {len(drift) - 60} more")
            return 1
        print("UP TO DATE: apps/ matches the sanitized upstream snapshots")
        return 0

    manifest.update(new_manifest)
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lock = {
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "generated_by": "scripts/sync_from_upstream.py",
        "note": "Commit/dirty state of each upstream repo when the snapshots in apps/ were produced.",
        "snapshot_source": "worktree" if worktree else "head",
        "upstreams": lock_upstreams,
    }
    LOCK_PATH.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {MANIFEST_PATH.name} and {LOCK_PATH.name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="dry-run: report drift without writing")
    ap.add_argument("--worktree", action="store_true", help="snapshot uncommitted working-tree edits instead of upstream HEAD")
    ap.add_argument("--no-audit", action="store_true", help="skip the post-sync cleanliness audit")
    ap.add_argument("--source-root", help="directory holding the upstream repo checkouts")
    args = ap.parse_args(argv)

    source_root = Path(args.source_root).resolve() if args.source_root else None
    rc = sync(check=args.check, source_root=source_root, worktree=args.worktree)
    if rc != 0 or args.check:
        return rc

    if not args.no_audit:
        sys.path.insert(0, str(HERE))
        from audit_clean import audit_tree, load_rules as load_audit_rules
        audit_rules = load_audit_rules()
        violations = audit_tree(REPO_ROOT, audit_rules)
        if violations:
            print(f"AUDIT FAILED: {len(violations)} violation(s)")
            seen = set()
            for rel, line, msg in violations:
                key = (rel, line, msg)
                if key in seen:
                    continue
                seen.add(key)
                loc = f"{rel}:{line}" if line else rel
                print(f"  {loc}: {msg}")
            return 1
        print("audit clean: no personal identifiers, store data or database files in the snapshot")
    return 0


if __name__ == "__main__":
    sys.exit(main())
