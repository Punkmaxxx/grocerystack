"""Reversible pre-write backups + import ledger for CoPOS imports.

Every write into a local SQLite database goes through ``BackupLedger.create``
BEFORE the first row is touched.  The snapshot lives next to the target
database (``<base>/backups/copos-bridge-<utc-timestamp>/``) and carries a
``manifest.json`` with the original paths, hashes and existence flags.
``backups/copos-bridge-ledger.jsonl`` is the append-only ledger used by the
CLI and the GUI to list and restore snapshots.

Restore is reversible too: it first takes a ``pre-restore`` safety snapshot of
the current state, then copies the backed-up files back (deleting files that
did not exist before the import).  Retention keeps the newest ``KEEP_DEFAULT``
(20) snapshots per target; older snapshot directories are removed and their
ledger rows are marked ``pruned_at`` (history stays visible).

Only stdlib is used (sqlite3 backup API, json, hashlib, uuid).
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path

LEDGER_NAME = "copos-bridge-ledger.jsonl"
BACKUP_PREFIX = "copos-bridge-"
KEEP_DEFAULT = 20
_LOCK = threading.RLock()


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_base_dir(target: str) -> str:
    """Directory that owns ``backups/`` for a DB file or databases folder."""
    path = os.path.abspath(str(target or "."))
    if os.path.isfile(path) or path.lower().endswith((".db", ".sqlite", ".sqlite3")):
        return os.path.dirname(path)
    # A not-yet-created .db file still looks like a file target.
    return path


def target_key(target: str) -> str:
    """Normalised ledger target used for per-target retention."""
    path = os.path.abspath(str(target or "."))
    if os.path.isfile(path) or path.lower().endswith((".db", ".sqlite", ".sqlite3")):
        return path
    return path


class BackupLedger:
    """SQLite snapshot creator + JSONL ledger + restore/prune operations."""

    def __init__(self, target: str):
        self.base_dir = backup_base_dir(target)
        self.root = os.path.join(self.base_dir, "backups")
        self.ledger_path = os.path.join(self.root, LEDGER_NAME)
        self._ensure_root()

    def _ensure_root(self) -> None:
        os.makedirs(self.root, exist_ok=True)

    # ------------------------------------------------------------------ ledger
    def records(self, include_pruned: bool = False) -> list[dict]:
        if not os.path.isfile(self.ledger_path):
            return []
        out: list[dict] = []
        with _LOCK:
            try:
                with open(self.ledger_path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except (ValueError, TypeError):
                            continue
                        if not isinstance(rec, dict) or not rec.get("id"):
                            continue
                        if not include_pruned and rec.get("pruned_at"):
                            continue
                        if not include_pruned and rec.get("deleted_at"):
                            continue
                        out.append(rec)
            except OSError:
                return []
        out.sort(key=lambda r: (r.get("created_at", ""), r.get("id", "")), reverse=True)
        return out

    def get(self, backup_id: str) -> dict | None:
        wanted = str(backup_id or "").strip()
        for rec in self.records(include_pruned=True):
            if rec.get("id") == wanted:
                return rec
        return None

    def _write_records(self, records: list[dict]) -> None:
        self._ensure_root()
        tmp = self.ledger_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            for rec in records:
                fh.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
        os.replace(tmp, self.ledger_path)

    def _append(self, record: dict) -> None:
        self._ensure_root()
        with _LOCK:
            with open(self.ledger_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, sort_keys=True, default=str) + "\n")

    def _update(self, backup_id: str, patch: dict) -> dict | None:
        with _LOCK:
            records = self.records(include_pruned=True)
            found = None
            for rec in records:
                if rec.get("id") == backup_id:
                    rec.update(patch)
                    found = rec
                    break
            if found is not None:
                self._write_records(records)
            return found

    # --------------------------------------------------------------- snapshot
    @staticmethod
    def _copy_sqlite_or_file(src_path: str, dest_path: str) -> None:
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        try:
            src = sqlite3.connect(src_path)
            dst = sqlite3.connect(dest_path)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        except sqlite3.Error:
            shutil.copy2(src_path, dest_path)
            for suffix in ("-wal", "-shm"):
                if os.path.isfile(src_path + suffix):
                    shutil.copy2(src_path + suffix, dest_path + suffix)

    def _new_dir(self) -> tuple[str, str]:
        now = _dt.datetime.now(_dt.timezone.utc)
        stamp = now.strftime("%Y%m%d-%H%M%S")
        backup_id = f"{stamp}-{now.microsecond:06d}-{uuid.uuid4().hex[:6]}"
        dest = os.path.join(self.root, f"{BACKUP_PREFIX}{backup_id}")
        while os.path.exists(dest):
            backup_id = f"{stamp}-{now.microsecond:06d}-{uuid.uuid4().hex[:8]}"
            dest = os.path.join(self.root, f"{BACKUP_PREFIX}{backup_id}")
        os.makedirs(dest, exist_ok=False)
        return backup_id, dest

    def create(self, kind: str, target: str, paths: list[str],
               *, source_files: list[str] | None = None,
               metadata: dict | None = None,
               summary: dict | None = None,
               event: str = "import",
               keep: int = KEEP_DEFAULT) -> dict:
        """Snapshot every path that an import is about to touch.

        Missing target files are recorded with ``existed: false`` so a restore
        removes files that the import created.
        """
        backup_id, dest = self._new_dir()
        created_at = _utc_now()
        tkey = target_key(target)
        files: list[dict] = []
        used_names: set[str] = set()
        for raw in sorted({os.path.abspath(str(p)) for p in (paths or []) if str(p or "").strip()}):
            existed = os.path.isfile(raw)
            entry = {
                "original": raw,
                "name": os.path.basename(raw),
                "existed": existed,
                "backup": "",
                "sha256": "",
                "size": 0,
            }
            if existed:
                name = os.path.basename(raw)
                if name in used_names:
                    stem, ext = os.path.splitext(name)
                    name = f"{stem}-{len(used_names)}{ext}"
                used_names.add(name)
                bpath = os.path.join(dest, name)
                self._copy_sqlite_or_file(raw, bpath)
                entry["backup"] = os.path.relpath(bpath, dest)
                entry["sha256"] = _sha256(bpath)
                entry["size"] = os.path.getsize(bpath)
            files.append(entry)
        manifest = {
            "schema_version": 1,
            "id": backup_id,
            "created_at": created_at,
            "event": event,
            "kind": kind,
            "target": tkey,
            "files": files,
            "source_files": list(source_files or []),
            "metadata": dict(metadata or {}),
            "summary": dict(summary or {}),
            "status": "pending",
        }
        manifest_path = os.path.join(dest, "manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=2, sort_keys=True, default=str)
        record = {
            "id": backup_id,
            "created_at": created_at,
            "event": event,
            "kind": kind,
            "target": tkey,
            "base_dir": self.base_dir,
            "backup_dir": dest,
            "manifest_path": manifest_path,
            "files": files,
            "source_files": manifest["source_files"],
            "metadata": manifest["metadata"],
            "summary": manifest["summary"],
            "status": "pending",
        }
        self._append(record)
        if event == "import":
            self.prune(keep=keep, target=tkey)
        return record

    def finalize(self, backup_id: str, summary: dict | None = None,
                 status: str = "applied") -> dict | None:
        """Attach the apply summary/status to the manifest and ledger row."""
        rec = self.get(str(backup_id or ""))
        if not rec:
            return None
        patch = {"status": status}
        if summary is not None:
            patch["summary"] = dict(summary)
        rec = self._update(rec["id"], patch) or rec
        manifest_path = rec.get("manifest_path") or ""
        if manifest_path and os.path.isfile(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as fh:
                    man = json.load(fh)
                man.update(patch)
                with open(manifest_path, "w", encoding="utf-8") as fh:
                    json.dump(man, fh, indent=2, sort_keys=True, default=str)
            except (OSError, ValueError):
                pass
        return rec

    # ---------------------------------------------------------------- restore
    def restore(self, backup_id: str) -> dict:
        """Restore the pre-import state recorded by ``backup_id``.

        Takes a ``pre-restore`` safety snapshot first; restored files that did
        not exist before the import are deleted (with their -wal/-shm sidecars).
        """
        wanted = str(backup_id or "").strip()
        records = self.records(include_pruned=True)
        rec = next((r for r in records if r.get("id") == wanted), None)
        if not rec:
            raise FileNotFoundError(f"Backup {wanted!r} was not found in {self.ledger_path}")
        if rec.get("pruned_at"):
            raise FileNotFoundError(f"Backup {wanted!r} was pruned at {rec['pruned_at']}")
        if rec.get("deleted_at"):
            raise FileNotFoundError(f"Backup {wanted!r} was deleted at {rec['deleted_at']}")
        if rec.get("event") == "restore":
            raise ValueError("That ledger entry is already a restore event, not a backup.")
        backup_dir = rec.get("backup_dir") or ""
        if not os.path.isdir(backup_dir):
            raise FileNotFoundError(f"Backup directory is missing: {backup_dir}")
        files = rec.get("files") or []
        current_paths = [f.get("original") for f in files if f.get("original")]
        # Safety snapshot of the current state before overwriting anything.
        safety = self.create(
            "pre-restore", rec.get("target") or self.base_dir, current_paths,
            metadata={"restore_of": rec.get("id")},
            summary={"restore_of": rec.get("id")},
            event="pre-restore", keep=KEEP_DEFAULT,
        )
        restored: list[str] = []
        removed: list[str] = []
        for entry in files:
            original = entry.get("original") or ""
            if not original:
                continue
            os.makedirs(os.path.dirname(original) or ".", exist_ok=True)
            if entry.get("existed"):
                bpath = os.path.join(backup_dir, entry.get("backup") or "")
                if not os.path.isfile(bpath):
                    raise FileNotFoundError(f"Backup file missing: {bpath}")
                expected = entry.get("sha256") or ""
                if expected and _sha256(bpath) != expected:
                    raise ValueError(f"Backup file checksum mismatch: {bpath}")
                self._copy_sqlite_or_file(bpath, original)
                restored.append(original)
            else:
                for suffix in ("", "-wal", "-shm"):
                    target_path = original + suffix
                    if os.path.isfile(target_path):
                        try:
                            os.remove(target_path)
                            if not suffix:
                                removed.append(original)
                        except OSError:
                            pass
        restored_at = _utc_now()
        restore_id = f"{restored_at.replace(':', '').replace('-', '')}-{uuid.uuid4().hex[:8]}"
        event = {
            "id": restore_id,
            "created_at": restored_at,
            "event": "restore",
            "kind": rec.get("kind") or "import",
            "target": rec.get("target") or self.base_dir,
            "restore_of": rec.get("id"),
            "backup_dir": backup_dir,
            "files": [{"original": p, "action": "restored"} for p in restored] +
                     [{"original": p, "action": "removed"} for p in removed],
            "safety_backup_id": safety.get("id"),
            "status": "restored",
        }
        self._append(event)
        return {
            "ok": True,
            "id": restore_id,
            "restore_of": rec.get("id"),
            "restored": restored,
            "removed": removed,
            "safety_backup_id": safety.get("id"),
            "safety_backup_dir": safety.get("backup_dir"),
        }

    # ---------------------------------------------------------------- cleanup
    def prune(self, keep: int = KEEP_DEFAULT, target: str | None = None) -> list[str]:
        """Keep the newest ``keep`` snapshots per target, delete older dirs."""
        keep = max(0, int(keep))
        tkey = target_key(target) if target else None
        with _LOCK:
            records = self.records(include_pruned=True)
            by_target: dict[str, list[dict]] = {}
            for rec in records:
                if rec.get("pruned_at") or rec.get("deleted_at"):
                    continue
                if rec.get("event") not in ("import", "pre-restore"):
                    continue
                if tkey is not None and rec.get("target") != tkey:
                    continue
                by_target.setdefault(str(rec.get("target") or ""), []).append(rec)
            pruned: list[str] = []
            changed = False
            now = _utc_now()
            for recs in by_target.values():
                recs.sort(key=lambda r: (r.get("created_at", ""), r.get("id", "")), reverse=True)
                for old in recs[keep:]:
                    bdir = old.get("backup_dir") or ""
                    if bdir and os.path.isdir(bdir):
                        shutil.rmtree(bdir, ignore_errors=True)
                    old["pruned_at"] = now
                    pruned.append(old.get("id", ""))
                    changed = True
            if changed:
                self._write_records(records)
            return pruned

    def delete(self, backup_id: str) -> dict:
        """Manual cleanup: remove one snapshot directory + mark its ledger row."""
        wanted = str(backup_id or "").strip()
        rec = self.get(wanted)
        if not rec:
            raise FileNotFoundError(f"Backup {wanted!r} was not found in {self.ledger_path}")
        if rec.get("event") == "restore":
            raise ValueError("Restore events do not have a backup directory to delete.")
        bdir = rec.get("backup_dir") or ""
        if bdir and os.path.isdir(bdir):
            shutil.rmtree(bdir, ignore_errors=True)
        self._update(wanted, {"deleted_at": _utc_now()})
        return {"ok": True, "id": wanted, "deleted_backup_dir": bdir}

    def format_row(self, rec: dict) -> str:
        files = rec.get("files") or []
        names = ", ".join(f.get("name", "") for f in files if f.get("name")) or "(no existing files)"
        summary = rec.get("summary") or {}
        meta = rec.get("metadata") or {}
        extra = ""
        if summary:
            bits = ", ".join(f"{k}={v}" for k, v in summary.items()
                             if k in ("added", "updated", "skipped", "conflicts", "updated_count"))[:80] if isinstance(summary, dict) else ""
            extra = f" · {bits}" if bits else ""
        return f"{rec.get('id','')}\t{rec.get('created_at','')}\t{rec.get('event','import')}/{rec.get('kind','')}\t{os.path.basename(rec.get('target',''))}\t{names}{extra}"
