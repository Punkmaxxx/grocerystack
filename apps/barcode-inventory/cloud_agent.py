#!/usr/bin/env python3
"""Background local-mode <-> cloud catalog sync adapter (barcode-inventory).

Local (non-Live) mode keeps its SQLite databases as the working copy.  This
module lets that copy participate in the shared multi-user cloud catalog
without manual Sync Data clicks, while preserving the additive guarantees:

* Pull — the incremental change feed (``GET /api/sync/changes?since=rev``) is
  applied to local SQLite databases.  Missing cloud rows, databases and
  categories are added locally.  Cloud-tracked rows (local ``rev`` > 0) are
  refreshed when the cloud copy's rev is newer and no local mutation for that
  UPC is pending in the outbox.  Purely local rows (``rev`` == 0 with content
  that differs from cloud) are never overwritten, and cloud tombstones only
  remove cloud-tracked rows.
* Push — additive ``POST /api/sync/inventory/add`` uploads databases,
  categories and product rows the cloud does not have yet; existing cloud
  rows and quantities are never overwritten.  Pending scan deltas are
  subtracted from the pushed snapshot quantity so the queued scan operations
  still apply exactly once (and queue the cloud lookup).
* Outbox — local mutations (scans, field edits, absolute quantity sets,
  deletes) are appended to a persistent queue with idempotent ``op_id``s and
  replayed in order against the cloud API; offline changes survive restarts.

All network calls happen on one background daemon thread.  The GUI thread
only enqueues outbox ops (under ``agent.lock``) and consumes events.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.parse
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import cloud_sync
from inventory_db import (
    ALL_FIELDS, EDITABLE_FIELDS, FLAG_FIELDS, INTEGER_FIELDS, PRICE_FIELDS,
    TEXT_FIELDS, CategoryRegistry, DatabaseRegistry, InventoryDB,
    coerce_flag_safe, display_label, slugify,
)

DEFAULT_PULL_INTERVAL = 30.0
ERROR_RETRY_INTERVAL = 8.0
REQUEST_TIMEOUT = 20
BULK_QTY_BATCH_SIZE = 40
BULK_QTY_PATH = "/api/inventory/products/quantity-batch"
PUSH_BATCH = 80


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _key(slug: str, upc: str) -> str:
    return f"{slug}:{upc}"


def editable_payload(fields: dict) -> dict:
    """Normalize a manual-edit dict into the cloud PATCH body subset."""
    out: dict = {}
    for key, value in (fields or {}).items():
        if key not in EDITABLE_FIELDS:
            continue
        if key in PRICE_FIELDS:
            if value is None or str(value).strip() == "":
                out[key] = None
            else:
                try:
                    out[key] = float(value)
                except (TypeError, ValueError):
                    continue
        elif key in FLAG_FIELDS:
            out[key] = coerce_flag_safe(value, key)
        elif key in INTEGER_FIELDS:
            try:
                out[key] = int(value or 0)
            except (TypeError, ValueError):
                continue
        else:
            out[key] = "" if value is None else str(value)
    return out


def _field_equal(name: str, a, b) -> bool:
    if name in PRICE_FIELDS:
        def norm(v):
            if v is None or v == "":
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        return norm(a) == norm(b)
    if name in FLAG_FIELDS:
        return coerce_flag_safe(a, name) == coerce_flag_safe(b, name)
    if name in INTEGER_FIELDS:
        try:
            return int(a or 0) == int(b or 0)
        except (TypeError, ValueError):
            return False
    if name == "lookup_status":
        a = "found" if a == "found" else "not_found"
        b = "found" if b == "found" else "not_found"
        return a == b
    return str(a if a is not None else "") == str(b if b is not None else "")


def rows_match(local: dict, cloud: dict) -> bool:
    """True when every content column matches (used to link seeded rows)."""
    for field in ALL_FIELDS:
        if field == "upc":
            continue
        if not _field_equal(field, local.get(field), cloud.get(field)):
            return False
    return True


class SyncedInventoryDB(InventoryDB):
    """InventoryDB whose local mutations also queue cloud outbox operations.

    Used for the current local-mode database in the GUI.  The wrapper holds
    the agent lock across the local write + outbox append so a concurrent
    background pull snapshot can never observe one without the other.
    """

    def __init__(self, path: str, agent, slug: str, label: str = "",
                 audit_getter=None):
        super().__init__(path)
        self.agent = agent
        self.slug = slug
        self.label = label
        self._audit_getter = audit_getter or (lambda: False)

    def _audit(self) -> bool:
        try:
            return bool(self._audit_getter())
        except Exception:
            return False

    def record_scan(self, code, info=None, sources=None, quantity_delta=1,
                    history=True):
        if self.agent is not None and int(quantity_delta) > 0:
            with self.agent.lock:
                rec = super().record_scan(code, info, sources, quantity_delta,
                                          history=history)
                self.agent.enqueue_scan(self.slug, code, quantity_delta,
                                        audit=self._audit(), label=self.label)
                return rec
        return super().record_scan(code, info, sources, quantity_delta,
                                   history=history)

    def update_fields(self, code, fields, base_fields=None, history=True):
        if self.agent is None:
            return super().update_fields(code, fields, history=history)
        with self.agent.lock:
            before = super().get(code)
            rec = super().update_fields(code, fields, history=history)
            if rec is not None:
                payload = editable_payload(fields)
                if payload:
                    baseline = dict(base_fields) if isinstance(base_fields, dict) \
                        else {key: (before or {}).get(key) for key in payload}
                    changed = {
                        key: value for key, value in payload.items()
                        if key not in baseline
                        or not _field_equal(key, baseline.get(key), value)
                    }
                    if changed:
                        send_base = {key: baseline[key] for key in changed
                                     if key in baseline}
                        self.agent.enqueue_edit(self.slug, code, changed,
                                                base_fields=send_base or None)
            return rec

    def set_quantity(self, code, quantity, history=True):
        if self.agent is None:
            return super().set_quantity(code, quantity, history=history)
        with self.agent.lock:
            before = super().get(code)
            super().set_quantity(code, quantity, history=history)
            rec = self.get(code)
            if rec is not None:
                self._enqueue_quantity_row(code, before, rec)
            return rec

    def _enqueue_quantity_row(self, code, before, rec) -> None:
        prev = before or {}
        payload = {
            "quantity_on_hand": int(rec["quantity_on_hand"]),
            "shelf_stock": int(rec["shelf_stock"]),
            "back_stock": int(rec["back_stock"]),
        }
        changed = {
            key: value for key, value in payload.items()
            if key not in prev or not _field_equal(key, prev.get(key), value)
        }
        if not changed:
            return
        base = {key: prev[key] for key in changed if key in prev}
        self.agent.enqueue_edit(self.slug, code, changed, kind="qty",
                                base_fields=base or None)

    def set_many_quantities(self, codes, quantity: int,
                            history: bool = True) -> dict:
        """Bulk-set quantity on hand, deferring outbox persistence to one save."""
        updated = 0
        skipped = 0
        failures: list[tuple[str, str]] = []
        if self.agent is None:
            for code in codes:
                try:
                    self.set_quantity(code, quantity, history=history)
                    updated += 1
                except Exception as exc:  # noqa: BLE001
                    failures.append((str(code), str(exc)))
            return {"updated": updated, "skipped": skipped,
                    "failures": failures}
        with self.agent.lock:
            entries = []
            for code in codes:
                before = super().get(code)
                if before is None:
                    continue
                old_qty = int(before.get("quantity_on_hand") or 0)
                if old_qty == int(quantity):
                    skipped += 1
                    continue
                try:
                    super().set_quantity(code, quantity, history=history)
                    rec = self.get(code)
                    if rec is None:
                        continue
                    updated += 1
                    prev = before or {}
                    payload = {
                        "quantity_on_hand": int(rec["quantity_on_hand"]),
                        "shelf_stock": int(rec["shelf_stock"]),
                        "back_stock": int(rec["back_stock"]),
                    }
                    changed = {
                        key: value for key, value in payload.items()
                        if key not in prev
                        or not _field_equal(key, prev.get(key), value)
                    }
                    if changed:
                        base = {key: prev[key] for key in changed
                                if key in prev}
                        entries.append((self.slug, str(code), changed, "qty",
                                        base or None))
                except Exception as exc:  # noqa: BLE001
                    failures.append((str(code), str(exc)))
            if entries:
                enqueue_many = getattr(self.agent, "enqueue_edits", None)
                if callable(enqueue_many):
                    enqueue_many(entries)
                else:
                    for slug, code, fields, kind, base in entries:
                        self.agent.enqueue_edit(slug, code, fields, kind=kind,
                                                base_fields=base)
        return {"updated": updated, "skipped": skipped,
                "failures": failures}

    def delete(self, code, history=True):
        if self.agent is None:
            return super().delete(code, history=history)
        with self.agent.lock:
            removed = super().delete(code, history=history)
            if removed:
                self.agent.enqueue_delete(self.slug, code)
            return removed

    def restore_product(self, rec):
        """Restore a deleted row locally and queue an explicit cloud restore."""
        if self.agent is None:
            return super().restore_product(rec)
        with self.agent.lock:
            restored = super().restore_product(rec)
            if restored:
                upc = str(rec.get("upc") or "")
                row = self.get(upc) or rec
                self.agent.enqueue_restore(self.slug, upc, row)
            return restored


class CloudAgent:
    """One background thread: pull change feed, additive push, outbox flush."""

    def __init__(self, registry: DatabaseRegistry,
                 cfg: cloud_sync.CloudConfig, *,
                 pull_interval: float | None = None,
                 emit=None, request=None, reload_config: bool = True):
        self.registry = registry
        self.cfg = cfg
        if pull_interval is None:
            raw = os.environ.get("BARCODE_SYNC_INTERVAL") or ""
            try:
                pull_interval = float(raw) if raw else DEFAULT_PULL_INTERVAL
            except ValueError:
                pull_interval = DEFAULT_PULL_INTERVAL
        self.pull_interval = max(1.0, float(pull_interval))
        self.emit = emit or (lambda ev: None)
        self._request_fn = request or self._default_request
        self._reload_config = reload_config

        self.lock = threading.RLock()
        self._tick_lock = threading.Lock()
        self._state = cloud_sync.load_sync_state(registry)
        self._outbox = cloud_sync.load_outbox(registry)
        self._inflight_id: str = ""
        self._inflight_ids: set[str] = set()

        self._stop = threading.Event()
        self._wake = threading.Event()
        self._resume_ev = threading.Event()
        self._resume_ev.set()
        self._thread: threading.Thread | None = None

        self._last_ok = ""
        self._last_error = ""
        self._was_error = False
        self._last_status = ""

    # -- request plumbing --------------------------------------------------
    def _default_request(self, method: str, path: str, payload=None,
                         timeout: int = REQUEST_TIMEOUT) -> dict:
        return cloud_sync.live_request(self.cfg, method, path, payload,
                                       timeout=timeout)

    def _request(self, method: str, path: str, payload=None,
                 timeout: int = REQUEST_TIMEOUT) -> dict:
        return self._request_fn(method, path, payload, timeout=timeout)

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="cloud-sync-agent")
        self._thread.start()

    def stop(self, timeout: float = 1.5) -> None:
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def pause(self, wait: bool = False) -> None:
        """Stop starting new sync passes; optionally wait for the current one."""
        self._resume_ev.clear()
        if wait:
            with self._tick_lock:
                pass

    def resume(self, reload: bool = False) -> None:
        if reload:
            self.reload()
        self._resume_ev.set()
        self._wake.set()

    def reload(self) -> None:
        """Re-read state/outbox (and saved cloud config) from disk."""
        with self.lock:
            self._state = cloud_sync.load_sync_state(self.registry)
            self._outbox = cloud_sync.load_outbox(self.registry)
        if self._reload_config:
            try:
                cfg = cloud_sync.load_cloud_config()
                if cfg.configured:
                    self.cfg = cfg
            except Exception:
                pass

    def _run(self) -> None:
        delay = 0.8
        while not self._stop.is_set():
            woke = self._wake.wait(delay)
            self._wake.clear()
            if self._stop.is_set():
                break
            if not self._resume_ev.is_set():
                delay = 0.25
                continue
            if woke:
                # Debounce bursts of scans into one pass.
                self._stop.wait(0.6)
                if self._stop.is_set():
                    break
            try:
                res = self.tick()
                ok = bool(res.get("ok", True))
                auth_error = bool(res.get("auth_error"))
            except Exception:
                ok = False
                auth_error = False
            if not self._resume_ev.is_set():
                delay = 0.25
            elif ok or auth_error:
                delay = self.pull_interval
            else:
                delay = min(self.pull_interval,
                            max(2.0, ERROR_RETRY_INTERVAL))

    # -- status / logging --------------------------------------------------
    def _log(self, text: str) -> None:
        self._emit({"type": "log", "text": text})

    def _emit(self, ev: dict) -> None:
        try:
            self.emit(ev)
        except Exception:
            pass

    def _emit_status(self, error: str = "", network_error: bool = False,
                     auth_error: bool = False, progress: bool = False) -> None:
        pending = len(self._outbox)
        if error:
            label = ("auth error — check sync token" if auth_error
                     else ("offline" if network_error else "error"))
            text = f"Cloud sync: {label}"
            if pending:
                text += f" · {pending} queued"
        elif pending:
            text = (f"Cloud sync: syncing — {pending} queued" if progress
                    else f"Cloud sync: {pending} queued")
        elif self._last_ok:
            text = f"Cloud sync: synced {self._last_ok}"
        else:
            text = "Cloud sync: on"
        if text != self._last_status:
            self._last_status = text
            self._emit({"type": "status", "text": text})

    # -- outbox recording (GUI thread, under self.lock) --------------------
    def _new_op(self, kind: str, method: str, path: str, body: dict,
                db_slug: str, upc: str) -> dict:
        oid = f"desk_{time.time_ns()}_{os.urandom(3).hex()}"
        body = dict(body)
        body["op_id"] = oid
        return {"op_id": oid, "kind": kind, "method": method, "path": path,
                "body": body, "db_slug": db_slug, "upc": upc,
                "created_at": _now_iso()}

    def _save_outbox_locked(self) -> None:
        cloud_sync.save_outbox(self.registry, self._outbox)

    def _wake_worker(self) -> None:
        self._wake.set()

    def _is_inflight_op(self, op: dict | None) -> bool:
        if not isinstance(op, dict):
            return False
        oid = str(op.get("op_id") or "")
        if not oid:
            return False
        return oid == self._inflight_id or oid in self._inflight_ids

    def _find_last_op_locked(self, key: str) -> dict | None:
        for op in reversed(self._outbox):
            if (op.get("db_slug") and op.get("upc")
                    and _key(op["db_slug"], op["upc"]) == key):
                return op
        return None

    def _pending_keys_locked(self) -> set[str]:
        return {
            _key(str(op.get("db_slug") or ""), str(op.get("upc") or ""))
            for op in self._outbox
            if op.get("db_slug") and op.get("upc")
        }

    def enqueue_scan(self, db_slug: str, upc: str, delta: int = 1,
                     audit: bool = False, label: str = "") -> dict:
        """Queue a cloud scan (atomic quantity increment) for a local scan."""
        with self.lock:
            key = _key(db_slug, upc)
            last = self._find_last_op_locked(key)
            if (last is not None and last.get("kind") == "scan"
                    and not bool((last.get("body") or {}).get("audit"))
                    and not audit and not self._is_inflight_op(last)):
                last["body"]["quantity_delta"] = (
                    int(last["body"].get("quantity_delta") or 0) + int(delta))
                self._save_outbox_locked()
                self._wake_worker()
                self._emit_status()
                return last
            body = {"db": db_slug, "upc": upc,
                    "quantity_delta": int(delta)}
            if audit:
                body["audit"] = True
            op = self._new_op("scan", "POST", "/api/inventory/scan", body,
                              db_slug, upc)
            self._outbox.append(op)
            self._save_outbox_locked()
            self._wake_worker()
            self._emit_status()
            return op

    def _path_product(self, db_slug: str, upc: str) -> str:
        return (f"/api/inventory/products/"
                f"{urllib.parse.quote(upc, safe='')}"
                f"?db={urllib.parse.quote(db_slug, safe='')}")

    def _path_product_restore(self, db_slug: str, upc: str) -> str:
        return (f"/api/inventory/products/"
                f"{urllib.parse.quote(upc, safe='')}/restore"
                f"?db={urllib.parse.quote(db_slug, safe='')}")

    def enqueue_lookup(self, db_slug: str, upc: str, info: dict | None = None,
                       sources: list[str] | None = None,
                       status: str = "found") -> dict:
        """Queue a completed desktop lookup result for cloud propagation.

        The Worker fills only empty cloud fields, marks lookup found when
        appropriate, and deletes the corresponding cloud lookup-queue entry so
        the web worker does not keep retrying items already identified locally.
        """
        with self.lock:
            key = _key(db_slug, upc)
            info = info if isinstance(info, dict) else {}
            fields = editable_payload({
                key_name: value for key_name, value in info.items()
                if key_name in TEXT_FIELDS or key_name in PRICE_FIELDS
            })
            payload = {
                "db_slug": db_slug, "upc": upc,
                "status": "found" if status == "found" else "not_found",
                "info": fields,
                "sources": [str(x) for x in (sources or []) if str(x).strip()],
                "clear_queue": True,
            }
            last = self._find_last_op_locked(key)
            if (last is not None and last.get("kind") == "lookup"
                    and not self._is_inflight_op(last)):
                body = dict(last.get("body") or {})
                body.update(payload)
                last["body"] = body
                self._save_outbox_locked()
                self._wake_worker()
                self._emit_status()
                return last
            op = self._new_op("lookup", "POST", "/api/sync/inventory/lookup",
                              payload, db_slug, upc)
            self._outbox.append(op)
            self._save_outbox_locked()
            self._wake_worker()
            self._emit_status()
            return op

    def enqueue_edit(self, db_slug: str, upc: str, fields: dict,
                     kind: str = "edit", base_fields: dict | None = None) -> dict:
        """Queue a cloud product PATCH (field edits / absolute quantity)."""
        with self.lock:
            op, changed = self._enqueue_edit_locked(
                db_slug, upc, fields, kind=kind, base_fields=base_fields)
            if changed:
                self._commit_outbox_change_locked()
            return op

    def enqueue_edits(self, entries) -> list[dict]:
        """Queue many PATCH edits and persist the outbox only once.

        Each entry is ``(db_slug, upc, fields, kind, base_fields)``. Used by
        bulk quantity edits so a large selection does not rewrite the outbox
        JSON file once per product.
        """
        ops: list[dict] = []
        with self.lock:
            changed = False
            for entry in entries:
                db_slug, upc, fields, kind, base_fields = entry
                op, did = self._enqueue_edit_locked(
                    db_slug, upc, fields, kind=kind, base_fields=base_fields)
                ops.append(op)
                changed = changed or did
            if changed:
                self._commit_outbox_change_locked()
        return ops

    def _commit_outbox_change_locked(self) -> None:
        self._save_outbox_locked()
        self._wake_worker()
        self._emit_status()

    def _enqueue_edit_locked(self, db_slug: str, upc: str, fields: dict,
                             kind: str = "edit",
                             base_fields: dict | None = None) -> tuple[dict, bool]:
        payload = dict(fields)
        key = _key(db_slug, upc)
        last = self._find_last_op_locked(key)
        if (last is not None and last.get("kind") in ("edit", "qty")
                and not self._is_inflight_op(last)):
            merged = bool(any(k != "quantity_on_hand" for k in payload))
            body = dict(last.get("body") or {})
            body.update(payload)
            if base_fields:
                merged_base = dict(body.get("base_fields") or {})
                for key_name, value in base_fields.items():
                    merged_base.setdefault(key_name, value)
                body["base_fields"] = merged_base
            last["body"] = body
            last["kind"] = "edit" if (merged or last.get("kind") == "edit") \
                else "qty"
            return last, True
        body = {"db": db_slug, **payload}
        if base_fields:
            body["base_fields"] = dict(base_fields)
        op = self._new_op(kind, "PATCH",
                          self._path_product(db_slug, upc), body,
                          db_slug, upc)
        self._outbox.append(op)
        return op, True

    def enqueue_quantity(self, db_slug: str, upc: str, quantity: int,
                         base_quantity: int | None = None) -> dict:
        base = None
        if base_quantity is not None:
            base = {"quantity_on_hand": int(base_quantity)}
        return self.enqueue_edit(db_slug, upc,
                                 {"quantity_on_hand": int(quantity)},
                                 kind="qty", base_fields=base)

    def enqueue_move(self, db_slug: str, to_slug: str, upc: str,
                     base_rev: int = 0, force: bool = False) -> dict:
        """Queue a cloud move of one product to another aisle database.

        ``base_rev`` is only sent when the local row is cloud-tracked (rev > 0);
        locally-owned rows (rev 0) omit it so a stale/absent guard can never
        abort the move and resurrect the source row. The local destination
        snapshot is attached so local edits survive the cloud move.
        """
        with self.lock:
            body: dict = {"from_db": db_slug, "to_db": to_slug}
            if int(base_rev or 0) > 0:
                body["base_rev"] = int(base_rev)
            if force:
                body["force"] = True
            try:
                dest_path = cloud_sync.local_db_path(self.registry, to_slug)
                if dest_path.is_file():
                    dest = InventoryDB(str(dest_path))
                    try:
                        rec = dest.get(upc)
                    finally:
                        dest.close()
                    if rec:
                        body["product"] = {
                            key: value for key, value in dict(rec).items()
                            if key in ALL_FIELDS
                        }
            except (sqlite3.Error, OSError):
                pass
            path = (f"/api/inventory/products/"
                    f"{urllib.parse.quote(upc, safe='')}/move"
                    f"?db={urllib.parse.quote(db_slug, safe='')}")
            op = self._new_op("move", "POST", path, body, db_slug, upc)
            self._outbox.append(op)
            self._save_outbox_locked()
            self._wake_worker()
            self._emit_status()
            return op

    def enqueue_delete(self, db_slug: str, upc: str) -> dict:
        """Queue a cloud product delete, superseding pending local ops for it."""
        with self.lock:
            key = _key(db_slug, upc)
            self._outbox = [
                op for op in self._outbox
                if not (op.get("db_slug") == db_slug and op.get("upc") == upc)
            ]
            body = {"db": db_slug}
            op = self._new_op("delete", "DELETE",
                              self._path_product(db_slug, upc), body,
                              db_slug, upc)
            self._outbox.append(op)
            self._save_outbox_locked()
            self._wake_worker()
            self._emit_status()
            return op

    def enqueue_restore(self, db_slug: str, upc: str, product: dict) -> dict:
        """Queue an explicit cloud restore of a deleted product snapshot.

        Supersedes pending local ops for the same product so a pending delete
        cannot re-delete the row after the undo.
        """
        with self.lock:
            self._outbox = [
                op for op in self._outbox
                if not (op.get("db_slug") == db_slug and op.get("upc") == upc)
            ]
            body = {"db": db_slug, "product": dict(product or {})}
            op = self._new_op("restore", "POST",
                              self._path_product_restore(db_slug, upc), body,
                              db_slug, upc)
            self._outbox.append(op)
            self._save_outbox_locked()
            self._wake_worker()
            self._emit_status()
            return op

    def enqueue_category_rename(self, old_name: str, new_name: str) -> dict:
        """Queue a cloud-wide category rename (products + category list)."""
        with self.lock:
            op = self._new_op(
                "category-rename", "PATCH", "/api/inventory/categories",
                {"name": old_name, "new_name": new_name, "ensure": True}, "", "")
            self._outbox.append(op)
            self._save_outbox_locked()
            self._wake_worker()
            self._emit_status()
            return op

    def enqueue_category_delete(self, name: str) -> dict:
        """Queue a cloud-wide category delete (refused if still in use)."""
        with self.lock:
            op = self._new_op(
                "category-delete", "DELETE", "/api/inventory/categories",
                {"name": name, "ensure": True}, "", "")
            self._outbox.append(op)
            self._save_outbox_locked()
            self._wake_worker()
            self._emit_status()
            return op

    def _drop_ops(self, op_ids) -> int:
        ids = {str(x) for x in op_ids if x}
        if not ids:
            return 0
        with self.lock:
            before = len(self._outbox)
            self._outbox = [op for op in self._outbox
                            if str(op.get("op_id")) not in ids]
            removed = before - len(self._outbox)
            if removed:
                self._save_outbox_locked()
            return removed

    def _remove_op(self, op_id: str) -> bool:
        return bool(self._drop_ops([op_id]))

    # -- local helpers -----------------------------------------------------
    def _label_for_slug_locked(self, slug: str) -> str:
        for label in self.registry.list_labels():
            if slugify(label) == slug:
                return label
        return display_label(slug)

    # -- pull --------------------------------------------------------------
    def pull_changes(self) -> dict:
        return self._pull_changes(return_rows=False)

    def _pull_changes(self, return_rows: bool = False) -> dict:
        with self.lock:
            since = int(self._state.get("rev") or 0)
        res = self._request("GET", f"/api/sync/changes?since={since}")
        changed: set[str] = set()
        summary = {
            "rev": since, "products_added": 0, "products_updated": 0,
            "products_deleted": 0, "products_linked": 0,
            "databases_added": 0, "categories_added": 0,
            "categories_removed": 0, "changed_slugs": [],
            "product_rows": res.get("inventory_products") or [],
        }
        rows = res.get("inventory_products") or []
        with self.lock:
            state = dict(self._state)
            cloud_keys = set(state.get("cloud_keys") or [])
            cloud_dbs = set(state.get("cloud_dbs") or [])
            cloud_deleted_dbs = set(state.get("cloud_deleted_dbs") or [])
            cloud_cats = set(state.get("cloud_categories") or [])
            pending = self._pending_keys_locked()

            # Databases: create missing local DB files; maintain active sets.
            for d in res.get("inventory_databases") or []:
                slug = str(d.get("slug") or "").strip()
                if not slug:
                    continue
                if int(d.get("deleted") or 0):
                    cloud_dbs.discard(slug)
                    cloud_deleted_dbs.add(slug)
                    continue
                cloud_deleted_dbs.discard(slug)
                cloud_dbs.add(slug)
                path = cloud_sync.local_db_path(self.registry, slug)
                if not path.is_file():
                    db = InventoryDB(str(path))
                    db.close()
                    summary["databases_added"] += 1
                    changed.add(slug)

            # Categories: add missing, remove tombstoned, and pick up renames.
            cat_reg = CategoryRegistry(base_dir=self.registry.base_dir)
            local_lower = {c.lower() for c in cat_reg.list_categories()}
            for row in res.get("inventory_categories") or []:
                name = str(row.get("name") or "").strip()
                if not name:
                    continue
                if int(row.get("deleted") or 0):
                    cloud_cats = {c for c in cloud_cats
                                  if c.lower() != name.lower()}
                    if name.lower() in local_lower:
                        ok, _msg = cat_reg.remove(name)
                        if ok:
                            summary["categories_removed"] += 1
                            local_lower.discard(name.lower())
                    continue
                cloud_cats = {c for c in cloud_cats
                              if c.lower() != name.lower()} | {name}
                if name.lower() not in local_lower:
                    ok, _msg = cat_reg.add(name)
                    if ok:
                        summary["categories_added"] += 1
                        local_lower.add(name.lower())

            # Products grouped by database slug.
            by_db: dict[str, list[dict]] = defaultdict(list)
            for p in rows:
                slug = str(p.get("db_slug") or "").strip()
                upc = str(p.get("upc") or "").strip()
                if slug and upc:
                    by_db[slug].append(p)

            for slug, prows in by_db.items():
                path = cloud_sync.local_db_path(self.registry, slug)
                db = InventoryDB(str(path))
                try:
                    for p in prows:
                        upc = str(p.get("upc") or "").strip()
                        key = _key(slug, upc)
                        deleted = bool(int(p.get("deleted") or 0))
                        try:
                            cloud_rev = int(p.get("rev") or 0)
                        except (TypeError, ValueError):
                            cloud_rev = 0
                        if key in pending:
                            # A local mutation owns this row until it flushes.
                            if deleted:
                                cloud_keys.discard(key)
                            else:
                                cloud_keys.add(key)
                            continue
                        local = db.get(upc)
                        if deleted:
                            cloud_keys.discard(key)
                            if (local is not None
                                    and int(local.get("rev") or 0) > 0):
                                if db.delete(upc, history=False):
                                    summary["products_deleted"] += 1
                                    changed.add(slug)
                            continue
                        cloud_keys.add(key)
                        if p.get("lookup_status") == "found":
                            try:
                                db.dequeue_lookup(upc)
                            except sqlite3.Error:
                                pass
                        if local is None:
                            if db.import_product(p, overwrite=False) == "added":
                                summary["products_added"] += 1
                                changed.add(slug)
                            continue
                        local_rev = int(local.get("rev") or 0)
                        if local_rev > 0 and cloud_rev > local_rev:
                            db.import_product(p, overwrite=True)
                            summary["products_updated"] += 1
                            changed.add(slug)
                        elif local_rev == 0 and cloud_rev > 0 \
                                and rows_match(local, p):
                            # Identical to cloud (e.g. catalog seeded before
                            # the adapter existed) -> start tracking cloud rev.
                            db.update_cloud_meta(
                                upc, cloud_rev,
                                created_by=(str(p.get("created_by"))
                                            if p.get("created_by") else None),
                                updated_by=(str(p.get("updated_by"))
                                            if p.get("updated_by") else None))
                            summary["products_linked"] += 1
                finally:
                    db.close()

            new_rev = int(res.get("rev") or since)
            if new_rev < since:
                new_rev = since
            dirty = new_rev != since
            old_state = self._state
            state["rev"] = new_rev
            state["cloud_keys"] = sorted(cloud_keys)
            state["cloud_dbs"] = sorted(cloud_dbs)
            state["cloud_deleted_dbs"] = sorted(cloud_deleted_dbs)
            state["cloud_categories"] = sorted(cloud_cats)
            if state != old_state:
                dirty = True
            if dirty:
                state["updated_at"] = _now_iso()
                self._state = state
                cloud_sync.save_sync_state(self.registry, state)
            summary["rev"] = new_rev
            summary["changed_slugs"] = sorted(changed)
        if return_rows:
            return summary
        out = dict(summary)
        out.pop("product_rows", None)
        return out

    # -- additive push of local additions ----------------------------------
    def _push_local_additions(self) -> tuple[dict, dict]:
        summary = {"databases_pushed": 0, "categories_pushed": 0,
                   "products_pushed": 0, "products_skipped": 0}
        confirm: dict[str, dict] = {}
        with self.lock:
            state = dict(self._state)
            cloud_keys = set(state.get("cloud_keys") or [])
            cloud_dbs = set(state.get("cloud_dbs") or [])
            deleted_dbs = set(state.get("cloud_deleted_dbs") or [])
            cloud_cats_lower = {str(c).lower()
                                for c in (state.get("cloud_categories") or [])}
            pending_by_key: dict[str, list[dict]] = defaultdict(list)
            for op in self._outbox:
                if op.get("db_slug") and op.get("upc"):
                    pending_by_key[_key(op["db_slug"], op["upc"])].append(op)

            db_defs: list[dict] = []
            local_rows: list[tuple[str, dict]] = []
            for idx, label in enumerate(self.registry.list_labels()):
                slug = slugify(label)
                if slug in deleted_dbs:
                    continue
                path = cloud_sync.local_db_path(self.registry, slug)
                if not path.is_file():
                    continue
                if slug not in cloud_dbs:
                    db_defs.append({"slug": slug, "label": label,
                                    "sort_order": idx})
                conn = sqlite3.connect(
                    "file:" + urllib.parse.quote(str(path)) + "?mode=ro",
                    uri=True)
                conn.row_factory = sqlite3.Row
                try:
                    rows = [dict(r) for r in
                            conn.execute("SELECT * FROM products").fetchall()]
                except sqlite3.Error:
                    rows = []
                finally:
                    conn.close()
                for rec in rows:
                    upc = str(rec.get("upc") or "").strip()
                    if not upc:
                        continue
                    key = _key(slug, upc)
                    if key in cloud_keys:
                        continue
                    ops = pending_by_key.get(key, [])
                    if any(op.get("kind") in ("delete", "restore") for op in ops):
                        continue
                    if any(op.get("kind") == "scan"
                           and bool((op.get("body") or {}).get("audit"))
                           for op in ops):
                        # Let the audit scan create the cloud row itself
                        # (conditional add + lookup queue).
                        continue
                    scan_delta = sum(
                        int((op.get("body") or {}).get("quantity_delta") or 0)
                        for op in ops if op.get("kind") == "scan")
                    pushed = dict(rec)
                    pushed["db_slug"] = slug
                    new_qty = int(rec.get("quantity_on_hand") or 0) - scan_delta
                    pushed["quantity_on_hand"] = new_qty
                    if scan_delta:
                        if new_qty < 0:
                            pushed["shelf_stock"] = new_qty
                            pushed["back_stock"] = 0
                        else:
                            shelf = max(0, int(rec.get("shelf_stock") or 0) - scan_delta)
                            pushed["shelf_stock"] = shelf
                            pushed["back_stock"] = max(
                                0, min(int(rec.get("back_stock") or 0),
                                       new_qty - shelf))
                    local_rows.append((key, pushed))
                    confirm[key] = {
                        "snapshot_updated_at": str(rec.get("updated_at") or ""),
                        "snapshot_qty": pushed["quantity_on_hand"],
                        "patch_ids": [op["op_id"] for op in ops
                                      if op.get("kind") in ("edit", "qty")],
                    }
            local_cats = CategoryRegistry(
                base_dir=self.registry.base_dir).list_categories()
            missing_cats = [c for c in local_cats
                            if str(c).lower() not in cloud_cats_lower]

        if not (db_defs or missing_cats or local_rows):
            return summary, {}

        batches = [local_rows[i:i + PUSH_BATCH]
                   for i in range(0, len(local_rows), PUSH_BATCH)] or [[]]
        pushed_keys: set[str] = set()
        for idx, chunk in enumerate(batches):
            payload = {
                "databases": db_defs if idx == 0 else [],
                "categories": missing_cats if idx == 0 else [],
                "products": [rec for _key_, rec in chunk],
            }
            res = self._request("POST", "/api/sync/inventory/add", payload)
            summary["products_pushed"] += int(res.get("products_added") or 0)
            summary["products_skipped"] += int(res.get("products_skipped") or 0)
            if idx == 0:
                summary["databases_pushed"] += int(
                    res.get("databases_added") or 0)
                summary["categories_pushed"] += int(
                    res.get("categories_added") or 0)
            with self.lock:
                st = self._state
                ck = set(st.get("cloud_keys") or [])
                cd = set(st.get("cloud_dbs") or [])
                cc = list(st.get("cloud_categories") or [])
                if idx == 0:
                    cd |= {d["slug"] for d in db_defs}
                    existing_lower = {str(c).lower() for c in cc}
                    for name in missing_cats:
                        if name.lower() not in existing_lower:
                            cc.append(name)
                            existing_lower.add(name.lower())
                for key, _rec in chunk:
                    ck.add(key)
                    pushed_keys.add(key)
                st["cloud_keys"] = sorted(ck)
                st["cloud_dbs"] = sorted(cd)
                st["cloud_categories"] = sorted(cc)
                st["updated_at"] = _now_iso()
                self._state = st
                cloud_sync.save_sync_state(self.registry, st)
        confirm = {k: v for k, v in confirm.items() if k in pushed_keys}
        return summary, confirm

    def _confirm_pushed(self, confirm: dict) -> dict:
        """Re-pull after an additive push to learn which rows were inserted.

        Only rows that appear in the change feed with the exact pushed
        snapshot (updated_at + quantity) were newly created; their already
        queued field-edit ops are redundant (snapshot included them) and are
        dropped.  Pending scan ops are kept so their deltas apply once and the
        cloud lookup gets queued.
        """
        out = {"confirmed": 0, "patch_ops_dropped": 0, "changed_slugs": []}
        pulled = self._pull_changes(return_rows=True)
        feed_by_key: dict[str, dict] = {}
        for p in pulled.get("product_rows") or []:
            slug = str(p.get("db_slug") or "")
            upc = str(p.get("upc") or "")
            if slug and upc and not int(p.get("deleted") or 0):
                feed_by_key[_key(slug, upc)] = p
        for key, info in confirm.items():
            p = feed_by_key.get(key)
            if not p:
                continue
            if str(p.get("updated_at") or "") != info["snapshot_updated_at"]:
                continue
            try:
                qty = int(p.get("quantity_on_hand") or 0)
            except (TypeError, ValueError):
                continue
            if qty != int(info["snapshot_qty"]):
                continue
            slug, upc = key.split(":", 1)
            with self.lock:
                path = cloud_sync.local_db_path(self.registry, slug)
                try:
                    db = InventoryDB(str(path))
                    try:
                        db.update_cloud_meta(upc, int(p.get("rev") or 0))
                    finally:
                        db.close()
                except sqlite3.Error:
                    pass
                out["confirmed"] += 1
            out["patch_ops_dropped"] += self._drop_ops(info.get("patch_ids") or [])
            if slug not in out["changed_slugs"]:
                out["changed_slugs"].append(slug)
        return out

    # -- outbox flush ------------------------------------------------------
    def _after_flush_success(self, op: dict, resp: dict,
                             save_state: bool = True) -> str:
        """Update local state from a successful mutation response."""
        note = ""
        kind = op.get("kind") or ""
        slug = str(op.get("db_slug") or "")
        upc = str(op.get("upc") or "")
        key = _key(slug, upc)
        if kind == "lookup":
            results = (resp or {}).get("results") if isinstance(resp, dict) else None
            if isinstance(results, list) and results:
                entry = next((r for r in results if isinstance(r, dict)
                              and str(r.get("db_slug")) == slug
                              and str(r.get("upc")) == upc), results[0])
                if isinstance(entry, dict):
                    resp = {"product": entry.get("product")}
        if kind == "move":
            to_slug = str((op.get("body") or {}).get("to_db")
                          or (resp or {}).get("to_db") or "")
            product = (resp or {}).get("product")
            with self.lock:
                st = self._state
                ck = set(st.get("cloud_keys") or [])
                ck.discard(key)
                if to_slug and upc:
                    ck.add(_key(to_slug, upc))
                st["cloud_keys"] = sorted(ck)
                st["updated_at"] = _now_iso()
                self._state = st
                cloud_sync.save_sync_state(self.registry, st)
            if to_slug and upc:
                try:
                    dest_path = cloud_sync.local_db_path(self.registry, to_slug)
                    db = InventoryDB(str(dest_path))
                    try:
                        if isinstance(product, dict) and product.get("upc"):
                            db.import_product(product, overwrite=True)
                        else:
                            db.update_cloud_meta(
                                upc, int((product or {}).get("rev") or 0))
                    finally:
                        db.close()
                except (sqlite3.Error, OSError):
                    pass
            return f"Cloud move synced: {upc} moved from {slug} to {to_slug or '?'}"
        with self.lock:
            st = self._state
            ck = set(st.get("cloud_keys") or [])
            if kind == "delete":
                ck.discard(key)
            elif slug and upc:
                ck.add(key)
            st["cloud_keys"] = sorted(ck)
            st["updated_at"] = _now_iso()
            self._state = st
            if save_state:
                cloud_sync.save_sync_state(self.registry, st)

            product = (resp or {}).get("product")
            audit = (resp or {}).get("audit") or {}
            if not (isinstance(product, dict) and product.get("upc") and slug):
                return note
            remaining = [o for o in self._outbox
                         if o.get("db_slug") == slug and o.get("upc") == upc]
            pending_edit = any(o.get("kind") in ("edit", "qty")
                               for o in remaining)
            pending_scan = sum(
                int((o.get("body") or {}).get("quantity_delta") or 0)
                for o in remaining if o.get("kind") == "scan")
            try:
                db = InventoryDB(
                    str(cloud_sync.local_db_path(self.registry, slug)))
                try:
                    if kind != "delete" and audit.get("ignored"):
                        # Another employee already added/edited the UPC:
                        # the cloud kept its row; adopt it locally.
                        db.import_product(product, overwrite=True)
                        note = (f"Cloud audit: {upc} already exists on the "
                                f"cloud — kept cloud data")
                    elif kind != "delete":
                        local_row = db.get(upc)
                        if local_row is not None:
                            if not pending_edit and kind in ("scan", "lookup"):
                                info: dict = {}
                                for field in TEXT_FIELDS:
                                    val = product.get(field)
                                    if val:
                                        info[field] = str(val)
                                for field in PRICE_FIELDS:
                                    if product.get(field) is not None:
                                        info[field] = product.get(field)
                                if product.get("lookup_status") == "found":
                                    info["lookup_status"] = "found"
                                sources = [
                                    s for s in str(product.get(
                                        "lookup_sources") or "").split(",")
                                    if s
                                ]
                                if info or sources:
                                    db.record_scan(upc, info, sources, 0, history=False)
                            if not pending_edit:
                                flag_updates = {}
                                for flag_field in FLAG_FIELDS:
                                    if flag_field in product:
                                        flag_updates[flag_field] = coerce_flag_safe(
                                            product.get(flag_field), flag_field)
                                if flag_updates:
                                    db.update_fields(upc, flag_updates, history=False)
                            if not pending_edit \
                                    and product.get("quantity_on_hand") is not None:
                                try:
                                    target = int(
                                        product.get("quantity_on_hand") or 0
                                    ) + pending_scan
                                except (TypeError, ValueError):
                                    target = None
                                if target is not None \
                                        and target != int(
                                            local_row.get("quantity_on_hand")
                                            or 0):
                                    db.set_quantity(upc, target, history=False)
                                if target is not None \
                                        and product.get("shelf_stock") is not None \
                                        and product.get("back_stock") is not None:
                                    try:
                                        if target < 0:
                                            back, shelf = 0, target
                                        else:
                                            back = min(max(0, int(product.get("back_stock") or 0)), target)
                                            shelf = target - back
                                        db.update_fields(upc, {
                                            "shelf_stock": shelf,
                                            "back_stock": back,
                                        }, history=False)
                                    except (TypeError, ValueError):
                                        pass
                            if product.get("lookup_status") == "found":
                                try:
                                    db.dequeue_lookup(upc)
                                except sqlite3.Error:
                                    pass
                            db.update_cloud_meta(
                                upc, int(product.get("rev") or 0),
                                created_by=(str(product.get("created_by"))
                                            if product.get("created_by")
                                            else None),
                                updated_by=(str(product.get("updated_by"))
                                            if product.get("updated_by")
                                            else None))
                    else:
                        db.update_cloud_meta(
                            upc, int(product.get("rev") or 0))
                finally:
                    db.close()
            except (sqlite3.Error, OSError):
                pass
        return note

    def _qty_batch_ops_locked(self) -> list[dict]:
        """Copy the leading run of distinct qty PATCH ops for one bulk call."""
        if len(self._outbox) < 2:
            return []
        batch: list[dict] = []
        seen: set[str] = set()
        for op in self._outbox:
            if len(batch) >= BULK_QTY_BATCH_SIZE:
                break
            if op.get("kind") != "qty" or op.get("method") != "PATCH":
                break
            body = op.get("body") if isinstance(op.get("body"), dict) else {}
            slug = str(op.get("db_slug") or "")
            upc = str(op.get("upc") or "")
            if (not slug or not upc or "quantity_on_hand" not in body
                    or not str(op.get("path") or "").startswith(
                        "/api/inventory/products/")):
                break
            key = _key(slug, upc)
            if key in seen:
                break
            seen.add(key)
            batch.append(json.loads(json.dumps(op)))
        return batch if len(batch) >= 2 else []

    def _flush_qty_batch(self, batch: list[dict], summary: dict) -> str:
        """Send a batch of qty ops. Returns ok / stop / fallback."""
        items = []
        for op in batch:
            body = op.get("body") if isinstance(op.get("body"), dict) else {}
            item = {
                "db_slug": str(op.get("db_slug") or ""),
                "upc": str(op.get("upc") or ""),
                "op_id": str(op.get("op_id") or ""),
            }
            for key in ("quantity_on_hand", "shelf_stock", "back_stock"):
                if key in body:
                    item[key] = body.get(key)
            base = body.get("base_fields")
            if isinstance(base, dict) and base:
                keep = {k: base.get(k) for k in
                        ("quantity_on_hand", "shelf_stock", "back_stock")
                        if k in base}
                if keep:
                    item["base_fields"] = keep
            items.append(item)
        op_ids = [str(op.get("op_id") or "") for op in batch if op.get("op_id")]
        with self.lock:
            self._inflight_id = ""
            self._inflight_ids = set(op_ids)
        try:
            resp = self._request(
                "POST", BULK_QTY_PATH,
                {"op_id": "bulkqty:" + (op_ids[0] if op_ids else ""),
                 "items": items},
                timeout=REQUEST_TIMEOUT)
        except cloud_sync.CloudSyncError as exc:
            status = int(getattr(exc, "status", 0) or 0)
            with self.lock:
                self._inflight_ids = set()
            if status in (401, 403):
                summary["auth_error"] = True
                summary["errors"].append(str(exc))
                return "stop"
            if status in (400, 404, 405, 409, 422):
                return "fallback"
            summary["network_error"] = True
            summary["errors"].append(str(exc))
            return "stop"
        except Exception as exc:
            with self.lock:
                self._inflight_ids = set()
            summary["network_error"] = True
            summary["errors"].append(str(exc))
            return "stop"
        with self.lock:
            self._inflight_ids = set()
        results = resp.get("results") if isinstance(resp, dict) else None
        if not isinstance(results, list) or len(results) != len(batch):
            summary["network_error"] = True
            summary["errors"].append(
                "Cloud bulk quantity response did not match the queued batch")
            return "stop"
        by_key: dict[str, dict] = {}
        for res in results:
            if isinstance(res, dict):
                by_key[_key(str(res.get("db_slug") or ""),
                            str(res.get("upc") or ""))] = res
        if any(_key(str(op.get("db_slug") or ""), str(op.get("upc") or ""))
               not in by_key for op in batch):
            summary["network_error"] = True
            summary["errors"].append(
                "Cloud bulk quantity response missed a product")
            return "stop"
        # Drop every in-flight op first: conflict safe-field retries must be
        # appended after the flushed batch is gone.
        self._drop_ops(op_ids)
        state_dirty = False
        for op in batch:
            key = _key(str(op.get("db_slug") or ""), str(op.get("upc") or ""))
            res = by_key[key]
            status = str(res.get("status") or "")
            slug = str(op.get("db_slug") or "")
            upc = str(op.get("upc") or "")
            if status in ("updated", "unchanged"):
                summary["flushed"] += 1
                note = self._after_flush_success(
                    op, {"product": res.get("product") or {}},
                    save_state=False)
                state_dirty = True
                if note:
                    summary["warnings"].append(note)
            elif status == "conflict":
                summary["dropped"] += 1
                conflicts = res.get("conflicts") if isinstance(
                    res.get("conflicts"), list) else []
                conflict_fields = {
                    str(c.get("field")) for c in conflicts
                    if isinstance(c, dict) and c.get("field")
                }
                labels = ", ".join(
                    str(c.get("label") or str(c.get("field")).replace("_", " "))
                    for c in conflicts if isinstance(c, dict)
                ) or ", ".join(sorted(conflict_fields))
                first = conflicts[0] if conflicts and isinstance(
                    conflicts[0], dict) else {}
                who = (first.get("updated_by")
                       or ((res.get("conflict") or {}).get("updated_by"))
                       or "another device")
                cloud_prod = res.get("product") if isinstance(
                    res.get("product"), dict) else {}
                body = op.get("body") if isinstance(op.get("body"), dict) else {}
                body_fields = editable_payload({
                    k: v for k, v in body.items() if k in EDITABLE_FIELDS
                })
                adopt = {
                    k: cloud_prod.get(k) for k in conflict_fields
                    if k in EDITABLE_FIELDS and k in cloud_prod
                }
                if adopt:
                    try:
                        path = cloud_sync.local_db_path(self.registry, slug)
                        if path.is_file():
                            db = InventoryDB(str(path))
                            try:
                                db.update_fields(upc, adopt, history=False)
                            finally:
                                db.close()
                    except (sqlite3.Error, OSError, ValueError):
                        pass
                safe = {
                    k: v for k, v in body_fields.items()
                    if k not in conflict_fields
                }
                if safe:
                    self.enqueue_edit(slug, upc, safe)
                    summary["warnings"].append(
                        f"Cloud conflict for {upc}: kept existing {labels} "
                        f"(changed by {who}); saving other fields")
                else:
                    summary["warnings"].append(
                        f"Cloud conflict for {upc}: kept existing {labels} "
                        f"(changed by {who}); qty skipped")
            elif status == "not_found":
                summary["dropped"] += 1
                summary["warnings"].append(
                    f"Cloud product {slug}/{upc} is missing or deleted — "
                    f"qty not synced")
            else:
                summary["dropped"] += 1
                reason = str(res.get("message") or res.get("error")
                             or status or "rejected")
                summary["warnings"].append(
                    f"Cloud rejected qty for {upc}: {reason}")
        if state_dirty:
            with self.lock:
                cloud_sync.save_sync_state(self.registry, self._state)
        with self.lock:
            still_pending = bool(self._outbox)
        if still_pending:
            self._emit_status(progress=True)
        return "ok"

    def flush_outbox(self) -> dict:
        summary = {"flushed": 0, "dropped": 0, "warnings": [],
                   "network_error": False, "auth_error": False,
                   "errors": [], "paused": False}
        warned_dbs: set[str] = set()
        bulk_enabled = True
        while True:
            if not self._resume_ev.is_set():
                summary["paused"] = True
                break
            batch: list[dict] = []
            if bulk_enabled:
                with self.lock:
                    if not self._outbox:
                        break
                    batch = self._qty_batch_ops_locked()
            if batch:
                outcome = self._flush_qty_batch(batch, summary)
                if outcome == "ok":
                    continue
                if outcome == "fallback":
                    bulk_enabled = False
                    continue
                break
            with self.lock:
                if not self._outbox:
                    break
                op = json.loads(json.dumps(self._outbox[0]))
                self._inflight_id = str(op.get("op_id") or "")
            rid = self._inflight_id
            drop = False
            resp = None
            retry_safe = None
            retry_move = None
            try:
                resp = self._request(op.get("method") or "POST",
                                     op.get("path") or "", op.get("body"))
            except cloud_sync.CloudConflictError as exc:
                data = exc.data or {}
                body_guess = op.get("body") if isinstance(op.get("body"), dict) else {}
                if op.get("kind") == "move" and not body_guess.get("force"):
                    conflict = data.get("conflict") if isinstance(
                        data.get("conflict"), dict) else {}
                    existing_dest = bool(conflict.get("existing_in_destination")) or \
                        "already exists" in str(data.get("message") or "").lower()
                    if not existing_dest:
                        retry_move = (str(op.get("db_slug") or ""),
                                      str(body_guess.get("to_db") or ""),
                                      str(op.get("upc") or ""))
                        summary["warnings"].append(
                            f"Cloud move for {op.get('upc')} changed on another "
                            f"device — retrying with local snapshot")
                    else:
                        drop = True
                        summary["dropped"] += 1
                        summary["warnings"].append(
                            f"Cloud conflict for move {op.get('upc')}: {exc} — "
                            f"run Sync Data override to force local moves")
                else:
                    drop = True
                    summary["dropped"] += 1
                    conflicts = data.get("conflicts") if isinstance(data, dict) else None
                    if (isinstance(conflicts, list) and conflicts
                            and op.get("kind") in ("edit", "qty")):
                        # Per-field default resolution: keep the cloud values for
                        # the conflicting fields, still apply the fields that did
                        # not conflict (no base_fields => last write wins for them).
                        conflict_fields = {
                            str(c.get("field")) for c in conflicts
                            if isinstance(c, dict) and c.get("field")
                        }
                        body_fields = editable_payload({
                            key: value for key, value in (op.get("body") or {}).items()
                            if key in EDITABLE_FIELDS
                        })
                        safe = {
                            key: value for key, value in body_fields.items()
                            if key not in conflict_fields
                        }
                        labels = ", ".join(
                            str(c.get("label") or str(c.get("field")).replace("_", " "))
                            for c in conflicts if isinstance(c, dict)
                        ) or ", ".join(sorted(conflict_fields))
                        first = conflicts[0] if isinstance(conflicts[0], dict) else {}
                        who = first.get("updated_by") or \
                            ((data.get("conflict") or {}).get("updated_by")) or \
                            "another device"
                        cloud_prod = data.get("product") or {}
                        adopt = {
                            key: cloud_prod.get(key)
                            for key in conflict_fields
                            if key in EDITABLE_FIELDS and key in cloud_prod
                        }
                        if adopt:
                            try:
                                path = cloud_sync.local_db_path(
                                    self.registry, str(op.get("db_slug") or ""))
                                if path.is_file():
                                    db = InventoryDB(str(path))
                                    try:
                                        db.update_fields(str(op.get("upc") or ""), adopt,
                                                         history=False)
                                    finally:
                                        db.close()
                            except (sqlite3.Error, OSError, ValueError):
                                pass
                        if safe:
                            retry_safe = (str(op.get("db_slug") or ""),
                                          str(op.get("upc") or ""), safe)
                            summary["warnings"].append(
                                f"Cloud conflict for {op.get('upc')}: kept existing "
                                f"{labels} (changed by {who}); saving other fields")
                        else:
                            summary["warnings"].append(
                                f"Cloud conflict for {op.get('upc')}: kept existing "
                                f"{labels} (changed by {who}); {op.get('kind')} skipped")
                    else:
                        target = (op.get("upc")
                                  or (op.get("body") or {}).get("name") or "")
                        summary["warnings"].append(
                            f"Cloud conflict for {op.get('kind')} {target} — "
                            f"skipped: {exc}")
            except cloud_sync.CloudSyncError as exc:
                status = int(getattr(exc, "status", 0) or 0)
                if status in (401, 403):
                    summary["auth_error"] = True
                    summary["errors"].append(str(exc))
                    with self.lock:
                        self._inflight_id = ""
                    break
                if status == 404:
                    drop = True
                    summary["dropped"] += 1
                    slug = str(op.get("db_slug") or "")
                    kind = op.get("kind")
                    if kind == "delete":
                        pass  # already gone in cloud
                    elif kind == "scan":
                        if slug not in warned_dbs:
                            warned_dbs.add(slug)
                            summary["warnings"].append(
                                f"Cloud database '{slug}' is missing or "
                                f"deleted — scan of {op.get('upc')} not synced")
                    else:
                        target = (op.get("upc")
                                  or (op.get("body") or {}).get("name") or "")
                        label = "Cloud category" if str(kind).startswith("category") \
                            else f"Cloud product {slug}/{op.get('upc')}"
                        summary["warnings"].append(
                            f"{label} {target} is missing or deleted — "
                            f"{kind} not synced")
                elif 400 <= status < 500:
                    drop = True
                    summary["dropped"] += 1
                    target = (op.get("upc")
                              or (op.get("body") or {}).get("name") or "")
                    summary["warnings"].append(
                        f"Cloud rejected {op.get('kind')} for "
                        f"{target}: {exc}")
                else:
                    summary["network_error"] = True
                    summary["errors"].append(str(exc))
                    with self.lock:
                        self._inflight_id = ""
                    break
            except Exception as exc:
                summary["network_error"] = True
                summary["errors"].append(str(exc))
                with self.lock:
                    self._inflight_id = ""
                break
            with self.lock:
                self._inflight_id = ""
            self._remove_op(rid)
            if retry_move:
                retry_db, retry_to, retry_upc = retry_move
                if retry_db and retry_to and retry_upc:
                    self.enqueue_move(retry_db, retry_to, retry_upc, force=True)
                continue
            if retry_safe:
                retry_db, retry_upc, retry_fields = retry_safe
                self.enqueue_edit(retry_db, retry_upc, retry_fields)
                continue
            if drop:
                continue
            summary["flushed"] += 1
            note = self._after_flush_success(op, resp or {})
            if note:
                summary["warnings"].append(note)
            if len(summary["warnings"]) > 25:
                break
        return summary

    # -- one full pass -----------------------------------------------------
    def tick(self) -> dict:
        """Run one sync pass: pull -> additive push -> confirm -> flush."""
        with self._tick_lock:
            return self._tick()

    def _tick(self) -> dict:
        summary = {"ok": True, "network_error": False, "auth_error": False,
                   "error": "", "pulled": {}, "pushed": {}, "flush": {},
                   "refresh_all": False, "refresh_slugs": []}
        changed: set[str] = set()
        try:
            if not self._resume_ev.is_set():
                return summary
            pulled = self._pull_changes()
            summary["pulled"] = pulled
            changed |= set(pulled.get("changed_slugs") or [])
            if pulled.get("databases_added"):
                summary["refresh_all"] = True
            if not self._resume_ev.is_set():
                self._emit_status()
                return summary
            pushed, confirm = self._push_local_additions()
            if confirm:
                conf = self._confirm_pushed(confirm)
                pushed["confirmed"] = conf["confirmed"]
                pushed["patch_ops_dropped"] = conf["patch_ops_dropped"]
                changed |= set(conf.get("changed_slugs") or [])
            summary["pushed"] = pushed
            if not self._resume_ev.is_set():
                self._emit_status()
                return summary
            flush = self.flush_outbox()
            summary["flush"] = flush
            for warn in flush.get("warnings") or []:
                self._log(warn)
            if flush.get("paused"):
                summary["paused"] = True
                self._emit_status()
                return summary
            if flush.get("network_error"):
                summary["ok"] = False
                summary["network_error"] = True
                summary["error"] = (flush.get("errors")
                                    or ["network error"])[0]
            elif flush.get("auth_error"):
                summary["ok"] = False
                summary["auth_error"] = True
                summary["error"] = (flush.get("errors")
                                    or ["authentication error"])[0]
        except cloud_sync.CloudSyncError as exc:
            status = int(getattr(exc, "status", 0) or 0)
            summary["ok"] = False
            summary["network_error"] = (status == 0 or status == 429
                                        or status >= 500)
            summary["auth_error"] = status in (401, 403)
            summary["error"] = str(exc)
        except Exception as exc:
            summary["ok"] = False
            summary["network_error"] = True
            summary["error"] = str(exc)

        ok = bool(summary.get("ok", True))
        o = summary.get("pulled")
        p: dict = o if isinstance(o, dict) else {}
        o2 = summary.get("pushed")
        pu: dict = o2 if isinstance(o2, dict) else {}
        if ok:
            bits = []
            if (p.get("products_added") or p.get("products_updated")
                    or p.get("products_deleted")):
                bits.append(
                    f"pulled +{p.get('products_added', 0)} new, "
                    f"~{p.get('products_updated', 0)} updated, "
                    f"-{p.get('products_deleted', 0)} deleted")
            if p.get("databases_added"):
                bits.append(f"+{p['databases_added']} cloud database(s)")
            if p.get("categories_added"):
                bits.append(f"+{p['categories_added']} category(ies)")
            if (pu.get("products_pushed") or pu.get("databases_pushed")
                    or pu.get("categories_pushed")):
                bits.append(
                    f"pushed {pu.get('products_pushed', 0)} item(s), "
                    f"{pu.get('databases_pushed', 0)} database(s), "
                    f"{pu.get('categories_pushed', 0)} category(ies)")
            if bits:
                self._log("Cloud sync: " + "; ".join(bits))
            if self._was_error:
                self._log("Cloud sync: connection restored — queued changes sent")
            self._was_error = False
            self._last_error = ""
            self._last_ok = datetime.now().strftime("%H:%M:%S")
        else:
            err = str(summary.get("error") or "sync error")
            if not self._was_error or err != self._last_error:
                self._log(f"Cloud sync offline/error: {err}")
            self._was_error = True
            self._last_error = err

        summary["refresh_slugs"] = sorted(changed)
        if changed or summary.get("refresh_all"):
            self._emit({"type": "refresh",
                        "slugs": sorted(changed),
                        "all": bool(summary.get("refresh_all"))})
        self._emit_status(
            error="" if ok else str(summary.get("error") or "error"),
            network_error=bool(summary.get("network_error")),
            auth_error=bool(summary.get("auth_error")),
        )
        return summary

    # -- introspection (tests / UI) ----------------------------------------
    def pending_ops(self) -> list[dict]:
        with self.lock:
            return [dict(op) for op in self._outbox]

    def __del__(self):
        try:
            self._stop.set()
            self._wake.set()
        except Exception:
            pass
