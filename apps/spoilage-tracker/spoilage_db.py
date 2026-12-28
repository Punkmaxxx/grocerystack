#!/usr/bin/env python3
"""Spoilage Tracker — data layer.

Reads the product databases created by the barcode-inventory scanner app
(reference catalogue) and keeps a separate SQLite store of
expiration-date / incoming-stock entries.  Stock-changing Spoilage operations
mirror their shelf/backstock/total units onto the corresponding Barcode
Inventory products database (see inventory_parity.py) so both inventories
stay in absolute parity:

    expirations(id, upc, expiration_date, quantity, source_db,
                recorded_at, updated_at)

Scanning a product in the GUI/CLI matches it against the reference
catalogue.  Delivery check-in asks for an expiration date plus shelf and
backstock units received at the same time; inventory check records a physical
count split by shelf/backstock
location and expiration-date lots.  Entries are listed by expiration date
with a status (Expired / Today / Tomorrow / In N days / ...); the report
covers the coming 7 days (today + next 6) and includes red-flag notices for
large quantities expiring in 3-4 days.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import sqlite3
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

APP_NAME = "Spoilage Tracker"
NOTE_MAX_LEN = 1000
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_STORE_NAME = "spoilage.db"
DEFAULT_DATABASE_LABEL = "default"
REPORT_DAYS = 6      # whole coming week: today + next 6 days (7-day window)
SOON_DAYS = 2        # entries this close (inclusive of today) are color-coded
RED_FLAG_DAYS = (3, 4)  # days ahead that trigger a sale-planning red flag
RED_FLAG_UNITS = 12     # minimum units expiring in RED_FLAG_DAYS to flag
SHORT_DATE_DAYS = 8     # deliveries expiring this many days (or fewer) are short-dated
TRASH_RETENTION_DAYS = 14  # deleted entries stay restorable in Trash for 14 days
SHORT_DATE_WARNING = (
    "YOU MAY HAVE BEEN SHORT-DATED BY THE VENDOR. PLEASE CONTACT YOUR MANAGER "
    "AND APPROPRIATE VENDOR, TO REPORT THIS INCIDENT AND RECIEVE CREDIT."
)
SHORT_DATE_TASK_TITLE = "Contact vendor for credit, investigate short-dated products"
LOCATIONS = ("shelf", "backstock")
DEFAULT_LOCATION = "backstock"
ENTRY_MODES = ("delivery", "inventory", "spoilage")
UNKNOWN_EXPIRY_DATE = "9999-12-31"
INVENTORY_OVERRIDE_NOTE = "Inventory override — verify expiration date"


def normalize_entry_mode(value, default="delivery") -> str:
    """Normalize entry mode (delivery / inventory / spoilage)."""
    s = str(value or "").strip().lower()
    return s if s in ENTRY_MODES else default


def normalize_location(value, default=DEFAULT_LOCATION) -> str:
    """Normalize shelf/backstock location; blank -> default."""
    s = str(value or "").strip().lower()
    if not s:
        return default
    if s in ("shelf", "shelves"):
        return "shelf"
    if s in ("backstock", "back stock", "back-stock", "storage"):
        return "backstock"
    raise ValueError("Location must be 'shelf' or 'backstock'.")


def red_flag_threshold(value=None) -> int:
    """Minimum units for a red flag (env SPOILAGE_RED_FLAG_UNITS / default 12)."""
    if value is not None:
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            pass
    raw = os.environ.get("SPOILAGE_RED_FLAG_UNITS")
    try:
        return max(1, int(raw)) if raw not in (None, "") else RED_FLAG_UNITS
    except (TypeError, ValueError):
        return RED_FLAG_UNITS

# --------------------------------------------------------------------------
# Reference databases (products created by the barcode-inventory scanner)
# --------------------------------------------------------------------------


def default_reference_dir() -> Path:
    """Where to look for the scanner app's product databases.

    Order: $SPOILAGE_REFERENCE_DIR, then a sibling ``barcode-inventory``
    repo's ``databases/`` folder, then ``./reference`` next to this script.
    """
    env = os.environ.get("SPOILAGE_REFERENCE_DIR")
    if env:
        return Path(env).expanduser()
    for candidate in (BASE_DIR.parent / "barcode-inventory" / "databases",
                      BASE_DIR / "reference"):
        if candidate.is_dir():
            return candidate
    return BASE_DIR.parent / "barcode-inventory" / "databases"


def slugify(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (label or "").strip().lower()).strip("-")
    return slug or "database"


def label_from_stem(stem: str) -> str:
    """'produce' -> 'Produce'."""
    words = [w for w in re.split(r"[-_]+", stem) if w]
    return " ".join(w[:1].upper() + w[1:] for w in words) or stem


class ReferenceCatalog:
    """Read-only index of products from the scanner app's labeled databases.

    Every ``*.db`` file in the reference directory with a ``products`` table
    is read once (and on :meth:`reload`).  ``order.json`` (written by the
    scanner app) is honoured for label ordering when present.
    """

    def __init__(self, reference_dir=None):
        self.reference_dir = (Path(reference_dir).expanduser()
                              if reference_dir else default_reference_dir())
        self.products: dict[str, dict] = {}
        self.labels: list[str] = []
        self.by_label: dict[str, list[str]] = {}
        self.paths_by_label: dict[str, Path] = {}
        self.errors: list[str] = []
        self.reload()

    # -- loading ---------------------------------------------------------
    def _db_files(self) -> list[tuple[str, Path]]:
        if not self.reference_dir.is_dir():
            return []
        order: list[str] = []
        try:
            data = json.loads((self.reference_dir / "order.json")
                              .read_text(encoding="utf-8"))
            if isinstance(data, list):
                order = [str(x) for x in data]
        except (OSError, ValueError, TypeError):
            order = []
        pos = {slugify(label): i for i, label in enumerate(order)}
        labelled = [(label_from_stem(p.stem), p)
                    for p in sorted(self.reference_dir.glob("*.db"))]
        labelled.sort(key=lambda item: (pos.get(slugify(item[0]), 10_000),
                                        item[0].lower()))
        return labelled

    def reload(self) -> None:
        products: dict[str, dict] = {}
        labels: list[str] = []
        by_label: dict[str, list[str]] = {}
        paths_by_label: dict[str, Path] = {}
        errors: list[str] = []

        # A reference "directory" may instead be a JSON catalogue snapshot
        # (written by sync / used by the cloud copy of the app).
        if self.reference_dir.is_file() and self.reference_dir.suffix.lower() == ".json":
            try:
                data = json.loads(self.reference_dir.read_text(encoding="utf-8"))
                raw_products = data.get("products") or {}
                labels = [str(x) for x in (data.get("labels") or [])]
                for key, row in raw_products.items():
                    upc = str(row.get("upc") or key).strip()
                    if not upc:
                        continue
                    products[upc] = {
                        "upc": upc,
                        "title": row.get("title") or "",
                        "brand": row.get("brand") or "",
                        "category": row.get("category") or "",
                        "size": row.get("size") or "",
                        "source": row.get("source") or "",
                    }
                    label = products[upc]["source"]
                    if label and label not in labels:
                        labels.append(label)
                by_label = {label: [upc for upc, p in products.items()
                                    if p.get("source") == label]
                            for label in labels}
            except Exception as exc:
                errors.append(f"{self.reference_dir.name}: {exc}")
            self.products = products
            self.labels = labels
            self.by_label = by_label
            self.paths_by_label = {}
            self.errors = errors
            return

        for label, path in self._db_files():
            try:
                uri = f"{path.resolve().as_uri()}?mode=ro"
                con = sqlite3.connect(uri, uri=True)
                con.row_factory = sqlite3.Row
                try:
                    cols = {r[1] for r in
                            con.execute("PRAGMA table_info(products)")}
                    if "upc" not in cols:
                        raise sqlite3.OperationalError("no products table")
                    wanted = ("upc", "title", "brand", "category", "size")
                    sel = ", ".join(c for c in wanted if c in cols)
                    rows = con.execute(
                        f"SELECT {sel} FROM products").fetchall()
                finally:
                    con.close()
            except Exception as exc:  # unreadable / not a scanner DB
                errors.append(f"{path.name}: {exc}")
                continue
            labels.append(label)
            by_label[label] = []
            paths_by_label[label] = path
            for r in rows:
                row = dict(r)
                upc = str(row.get("upc") or "").strip()
                if not upc or upc in products:
                    continue
                products[upc] = {
                    "upc": upc,
                    "title": row.get("title") or "",
                    "brand": row.get("brand") or "",
                    "category": row.get("category") or "",
                    "size": row.get("size") or "",
                    "source": label,
                }
                by_label[label].append(upc)
        self.products = products
        self.labels = labels
        self.by_label = by_label
        self.paths_by_label = paths_by_label
        self.errors = errors

    # -- queries ---------------------------------------------------------
    def lookup(self, code: str) -> dict | None:
        return self.products.get(str(code or "").strip())

    def path_for_label(self, label: str) -> Path | None:
        """Resolve a reference label to the writable scanner SQLite file."""
        wanted = slugify(str(label or "").strip())
        if not wanted:
            return None
        for lbl, path in self.paths_by_label.items():
            if slugify(lbl) == wanted:
                return path
        ref_dir = getattr(self, "reference_dir", None)
        if ref_dir is not None and ref_dir.is_dir():
            for cand in sorted(ref_dir.glob("*.db")):
                if slugify(label_from_stem(cand.stem)) == wanted:
                    return cand
        return None

    @property
    def product_count(self) -> int:
        return len(self.products)

    def to_dict(self) -> dict:
        """Serializable snapshot (used for the cloud/offline JSON catalogue)."""
        return {
            "version": 1,
            "labels": list(self.labels),
            "products": {upc: dict(p) for upc, p in self.products.items()},
            "by_label": {label: list(upcs)
                         for label, upcs in self.by_label.items()},
        }


def catalog_to_dict(catalog: ReferenceCatalog) -> dict:
    return catalog.to_dict()


def save_catalog_json(catalog: ReferenceCatalog, path) -> None:
    Path(path).write_text(
        json.dumps(catalog.to_dict(), ensure_ascii=False, indent=1),
        encoding="utf-8")


# --------------------------------------------------------------------------
# Codes, dates, quantities
# --------------------------------------------------------------------------


def normalize_code(raw: str) -> str:
    """Trim whitespace/newlines the scanner may append; never strip zeros.

    Also repairs a doubled-key scanner/filter glitch (each digit repeated,
    16/24/26/28 chars -> 8/12/13/14-digit code).
    """
    code = (raw or "").strip()
    if len(code) in (16, 24, 26, 28) and code[0::2] == code[1::2]:
        return code[0::2]
    return code


def is_valid_gtin(code: str) -> bool:
    """GTIN check digit (8-14 digits, incl. UPC-A / EAN-13 / GTIN-14)."""
    if not code or not code.isdigit() or not (8 <= len(code) <= 14):
        return False
    total = sum(int(c) * (3 if i % 2 == 0 else 1)
                for i, c in enumerate(reversed(code[:-1])))
    return (10 - total % 10) % 10 == int(code[-1])


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y",
                 "%m/%d/%y", "%b %d, %Y", "%B %d, %Y", "%d %b %Y",
                 "%d %B %Y")


def parse_date_input(value, today: date | None = None) -> str:
    """Validate an expiration date and return ISO ``YYYY-MM-DD``.

    Accepts YYYY-MM-DD, MM/DD/YYYY, M/D/YY, 'Dec 25, 2026', etc.  A bare
    ``MM/DD`` (e.g. ``12/25``) uses the current year, rolling to next year
    when that date is already well past (>183 days ago).  Raises
    ``ValueError`` with a short user-facing message.
    """
    today = today or date.today()
    s = str(value or "").strip()
    if not s:
        raise ValueError("Enter the expiration date (YYYY-MM-DD).")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})", s)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        try:
            parsed = date(today.year, month, day)
        except ValueError:
            raise ValueError(f"'{s}' is not a valid date.")
        if (today - parsed).days > 183:
            try:
                parsed = parsed.replace(year=today.year + 1)
            except ValueError:  # Feb 29 on a non-leap year
                raise ValueError(f"'{s}' is not a valid date.")
        return parsed.isoformat()
    raise ValueError("Use YYYY-MM-DD (or MM/DD/YYYY) for the expiration date.")


def parse_quantity(value) -> int:
    """Validate stock/inventory: a whole number >= 0. Raises ValueError."""
    s = str(value if value is not None else "").strip()
    if not s:
        raise ValueError("Enter the stock / inventory quantity.")
    if not re.fullmatch(r"\d+", s):
        raise ValueError("Stock / inventory must be a whole number (0 or more).")
    qty = int(s)
    if qty > 10_000_000:
        raise ValueError("Stock / inventory is too large.")
    return qty


def parse_split_quantity(value, label: str = "Stock / inventory") -> int:
    """Validate one side of a delivery split: blank/None -> 0, else whole >= 0.

    Raises ValueError with a field-specific message.
    """
    s = str(value if value is not None else "").strip()
    if not s:
        return 0
    if not re.fullmatch(r"\d+", s):
        raise ValueError(f"{label} must be a whole number (0 or more).")
    qty = int(s)
    if qty > 10_000_000:
        raise ValueError(f"{label} is too large.")
    return qty


def normalize_note(value) -> str:
    """Trim and validate a shared worker/manager note on an entry."""
    s = str(value if value is not None else "").replace("\r\n", "\n").strip()
    if len(s) > NOTE_MAX_LEN:
        raise ValueError(f"Note is too long (max {NOTE_MAX_LEN} characters).")
    return s


def combine_notes(values) -> str:
    """Join distinct non-empty notes for a merged product/date entry."""
    out = []
    for value in values or []:
        text = normalize_note(value) if value else ""
        if text and text not in out:
            out.append(text)
    return " · ".join(out)


def days_until(expiration_date: str, today: date | None = None) -> int:
    """Days from today until the ISO expiration date (negative = overdue)."""
    today = today or date.today()
    return (date.fromisoformat(expiration_date) - today).days


def is_short_dated(expiration_date: str, today: date | None = None,
                   days: int = SHORT_DATE_DAYS) -> bool:
    """True when the expiration date is <= ``days`` days away (or already past)."""
    try:
        return days_until(expiration_date, today) <= int(days)
    except (TypeError, ValueError):
        return False


def expiry_status(expiration_date: str,
                  today: date | None = None) -> tuple[str, str]:
    """Return (label, level) for one expiration date.

    levels: expired | today | tomorrow | two_days | upcoming | ok
    (today/tomorrow/two_days get red/orange/yellow highlighting).
    """
    days = days_until(expiration_date, today)
    if days < 0:
        return (f"Expired {abs(days)}d", "expired")
    if days == 0:
        return ("Today", "today")
    if days == 1:
        return ("Tomorrow", "tomorrow")
    if days == 2:
        return ("In 2 days", "two_days")
    if days <= 7:
        return (f"In {days} days", "upcoming")
    return (f"In {days} days", "ok")


# --------------------------------------------------------------------------
# Spoilage store (expiration-date entries in their own SQLite database)
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS expirations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    upc             TEXT NOT NULL,
    expiration_date TEXT NOT NULL,              -- ISO YYYY-MM-DD
    quantity        INTEGER NOT NULL DEFAULT 0, -- stock / inventory received
    source_db       TEXT DEFAULT '',            -- reference database label
    location        TEXT NOT NULL DEFAULT 'backstock', -- shelf | backstock
    entry_mode      TEXT NOT NULL DEFAULT 'delivery',  -- delivery | inventory
    thrown_away     INTEGER NOT NULL DEFAULT 0, -- units thrown away/spoiled
    note            TEXT NOT NULL DEFAULT '',   -- shared worker/manager note
    short_dated     INTEGER NOT NULL DEFAULT 0, -- delivery received <=8 days before expiry
    recorded_at     TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    client_key      TEXT,                       -- stable id for desktop<->D1 sync
    cloud_id        INTEGER,                    -- D1 expirations.id once synced
    cloud_rev       INTEGER NOT NULL DEFAULT 0,
    cloud_synced_at TEXT NOT NULL DEFAULT '',
    cloud_synced_local_at TEXT NOT NULL DEFAULT '',
    cloud_base_json TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_expirations_date ON expirations(expiration_date);
CREATE INDEX IF NOT EXISTS idx_expirations_upc  ON expirations(upc);
CREATE TABLE IF NOT EXISTS trash (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id      INTEGER,
    client_key    TEXT NOT NULL DEFAULT '',
    cloud_id      INTEGER,
    deleted_at    TEXT NOT NULL,
    snapshot_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trash_deleted_at ON trash(deleted_at);
CREATE TABLE IF NOT EXISTS sync_deleted (
    client_key  TEXT PRIMARY KEY,
    cloud_id    INTEGER,
    deleted_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS edit_history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    username     TEXT NOT NULL,
    actor        TEXT NOT NULL DEFAULT '',
    action       TEXT NOT NULL,
    target       TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL DEFAULT '',
    before_json  TEXT NOT NULL DEFAULT '',
    after_json   TEXT NOT NULL DEFAULT '',
    changes_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spoil_edit_history_user
    ON edit_history(username, id DESC);
"""


def desktop_history_user() -> str:
    """Stable local user key for per-user undo history (desktop has no login)."""
    override = (os.environ.get("SPOILAGE_UNDO_USER")
                or os.environ.get("INVENTORY_UNDO_USER") or "").strip()
    if override:
        return override.lower()[:100]
    try:
        name = getpass.getuser()
    except Exception:
        name = os.environ.get("USER") or os.environ.get("USERNAME") or "local"
    return (str(name).strip() or "local").lower()[:100]


def desktop_history_actor() -> str:
    override = (os.environ.get("SPOILAGE_UNDO_USER")
                or os.environ.get("INVENTORY_UNDO_USER") or "").strip()
    if override:
        return override[:80]
    try:
        name = getpass.getuser()
    except Exception:
        name = os.environ.get("USER") or os.environ.get("USERNAME") or "local"
    return str(name).strip() or "local"

EXPORT_FIELDS = ("upc", "title", "brand", "category", "size",
                 "location", "entry_mode", "thrown_away", "remaining_quantity",
                 "expiration_date", "days_until",
                 "status", "quantity", "source_db", "note",
                 "recorded_at", "updated_at", "id")


def default_store_path() -> Path:
    env = os.environ.get("SPOILAGE_STORE")
    if env:
        return Path(env).expanduser()
    return BASE_DIR / DEFAULT_STORE_NAME


class SpoilageStore:
    """SQLite store for expiration-date / incoming-stock entries."""

    def __init__(self, path=None):
        self.path = str(path) if path else str(default_store_path())
        parent = Path(self.path).parent
        if str(parent) not in ("", "."):
            parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        with self._lock:
            self.conn.executescript(SCHEMA)
            self._migrate_columns_locked()
            self._ensure_client_keys_locked()
            self.conn.commit()
            self.purge_expired_trash()

    def _migrate_columns_locked(self) -> None:
        """Add later columns to an existing local database in place."""
        cols = {r["name"] for r in self.conn.execute(
            "PRAGMA table_info(expirations)").fetchall()}
        additions = (
            ("location", "TEXT NOT NULL DEFAULT 'backstock'"),
            ("entry_mode", "TEXT NOT NULL DEFAULT 'delivery'"),
            ("thrown_away", "INTEGER NOT NULL DEFAULT 0"),
            ("note", "TEXT NOT NULL DEFAULT ''"),
            ("short_dated", "INTEGER NOT NULL DEFAULT 0"),
            ("client_key", "TEXT"),
            ("cloud_id", "INTEGER"),
            ("cloud_rev", "INTEGER NOT NULL DEFAULT 0"),
            ("cloud_synced_at", "TEXT NOT NULL DEFAULT ''"),
            ("cloud_synced_local_at", "TEXT NOT NULL DEFAULT ''"),
            ("cloud_base_json", "TEXT NOT NULL DEFAULT ''"),
            ("cloud_restore_pending", "INTEGER NOT NULL DEFAULT 0"),
        )
        for name, decl in additions:
            if name not in cols:
                self.conn.execute(
                    f"ALTER TABLE expirations ADD COLUMN {name} {decl}")
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_expirations_client_key "
            "ON expirations(client_key) WHERE client_key IS NOT NULL AND client_key != ''")
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS sync_deleted (
                   client_key TEXT PRIMARY KEY,
                   cloud_id INTEGER,
                   deleted_at TEXT NOT NULL)""")
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS trash (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   entry_id INTEGER,
                   client_key TEXT NOT NULL DEFAULT '',
                   cloud_id INTEGER,
                   deleted_at TEXT NOT NULL,
                   snapshot_json TEXT NOT NULL)""")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_trash_deleted_at ON trash(deleted_at)")

    def _ensure_client_keys_locked(self) -> int:
        """Give every local entry a stable client_key for cloud sync."""
        rows = self.conn.execute(
            "SELECT id FROM expirations WHERE client_key IS NULL OR client_key = ''"
        ).fetchall()
        for row in rows:
            self.conn.execute(
                "UPDATE expirations SET client_key = ? WHERE id = ?",
                (f"desk-{uuid.uuid4().hex}", int(row["id"])))
        return len(rows)

    def ensure_sync_keys(self) -> int:
        with self._lock:
            n = self._ensure_client_keys_locked()
            self.conn.commit()
        return n

    # -- per-user undo history -------------------------------------------
    HISTORY_MAX_KEEP = 20
    HISTORY_ENTRY_FIELDS = (
        "upc", "expiration_date", "quantity", "location", "entry_mode",
        "thrown_away", "source_db", "note",
    )

    def history_username(self) -> str:
        return str(getattr(self, "history_user", "") or desktop_history_user()).strip().lower()[:100]

    def history_actor(self) -> str:
        return str(getattr(self, "history_actor_name", "") or desktop_history_actor())[:80]

    @staticmethod
    def _entry_snapshot(row) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        if "location" in out:
            out["location"] = normalize_location(out.get("location"))
        if "entry_mode" in out:
            out["entry_mode"] = normalize_entry_mode(out.get("entry_mode"))
        return out

    @staticmethod
    def _history_values_equal(field: str, a, b) -> bool:
        if field in ("quantity", "thrown_away"):
            try:
                return int(a or 0) == int(b or 0)
            except (TypeError, ValueError):
                return False
        if field == "location":
            return normalize_location(a) == normalize_location(b)
        return ("" if a is None else str(a)) == ("" if b is None else str(b))

    @staticmethod
    def _history_label(field: str) -> str:
        return {
            "expiration_date": "Expires", "quantity": "Units",
            "location": "Location", "thrown_away": "Thrown away",
            "entry_mode": "Mode", "source_db": "Source", "upc": "UPC",
            "note": "Note",
        }.get(field, field)

    @staticmethod
    def _history_value_text(value) -> str:
        if value is None or value == "":
            return "—"
        text = str(value)
        return text if len(text) <= 32 else text[:29] + "…"

    def _spoilage_history_summary(self, kind: str, before: dict | None,
                                  after: dict | None, changes: dict,
                                  entry_id) -> str:
        bits = []
        for field, change in list((changes or {}).items())[:4]:
            bits.append(f"{self._history_label(field)} "
                        f"{self._history_value_text(change.get('before'))} → "
                        f"{self._history_value_text(change.get('after'))}")
        upc = (after or {}).get("upc") or (before or {}).get("upc") or ""
        if before is None:
            return (f"Added entry #{entry_id}: UPC {upc} · expires "
                    f"{(after or {}).get('expiration_date', '')} · "
                    f"{after.get('quantity', 0) if after else 0} unit(s) · "
                    f"{(after or {}).get('location', '')}")
        if after is None:
            return (f"Deleted entry #{entry_id}: UPC {upc} · expires "
                    f"{before.get('expiration_date', '')} · {before.get('quantity', 0)} unit(s)")
        label = {"throw-away": "Thrown away", "edit": "Edit entry",
                 "note-edit": "Note edited", "audit-stock": "Stock audit",
                 "inventory-override": "Inventory override"}.get(kind, "Edit entry")
        return (f"{label} #{entry_id}: UPC {upc}" +
                (" — " + ", ".join(bits) if bits else ""))

    def _record_history_locked(self, action: str, target, summary: str,
                               before, after, changes: dict | None = None) -> None:
        self.conn.execute(
            "INSERT INTO edit_history (username, actor, action, target, summary, "
            "before_json, after_json, changes_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.history_username(), self.history_actor(),
                str(action)[:80], str(target)[:120], str(summary)[:400],
                "" if before is None else json.dumps(before, sort_keys=True, default=str),
                "" if after is None else json.dumps(after, sort_keys=True, default=str),
                json.dumps(changes or {}, sort_keys=True, default=str),
                now_iso(),
            ),
        )
        self.conn.execute(
            "DELETE FROM edit_history WHERE username = ? AND id NOT IN "
            "(SELECT id FROM edit_history WHERE username = ? ORDER BY id DESC LIMIT ?)",
            (self.history_username(), self.history_username(), self.HISTORY_MAX_KEEP),
        )
        self.conn.commit()

    def recent_edits(self, limit: int = 10, username: str | None = None) -> list[dict]:
        username = (username or self.history_username()).strip().lower()
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, action, target, summary, actor, created_at, changes_json "
                "FROM edit_history WHERE username = ? ORDER BY id DESC LIMIT ?",
                (username, max(1, min(int(limit or 10), 20))),
            ).fetchall()
        out = []
        for row in rows:
            entry = dict(row)
            try:
                entry["changes"] = json.loads(entry.get("changes_json") or "{}")
            except ValueError:
                entry["changes"] = {}
            out.append(entry)
        return out

    def _entry_changes(self, before: dict | None, after: dict | None,
                       fields=None) -> dict:
        fields = tuple(fields) if fields is not None else self.HISTORY_ENTRY_FIELDS
        out = {}
        for field in fields:
            if field not in self.HISTORY_ENTRY_FIELDS:
                continue
            b = before.get(field) if before else None
            a = after.get(field) if after else None
            if not self._history_values_equal(field, b, a):
                out[field] = {"before": b, "after": a}
        return out

    def _location_rows_locked(self, upc: str, location: str) -> list[sqlite3.Row]:
        loc = normalize_location(location)
        if loc == "backstock":
            return self.conn.execute(
                "SELECT * FROM expirations WHERE upc = ? AND "
                "(location = ? OR location = '' OR location IS NULL)",
                (upc, loc)).fetchall()
        return self.conn.execute(
            "SELECT * FROM expirations WHERE upc = ? AND location = ?",
            (upc, loc)).fetchall()

    def _date_rows_locked(self, upc: str, expiration_date: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM expirations WHERE upc = ? AND expiration_date = ? "
            "ORDER BY id ASC", (upc, expiration_date)).fetchall()

    def _set_group_note_locked(self, upc: str, expiration_date: str, note: str) -> int:
        """Write one shared note value to every lot in a product/date group."""
        clean = normalize_note(note)
        rows = self._date_rows_locked(upc, expiration_date)
        now = now_iso()
        for row in rows:
            self.conn.execute(
                "UPDATE expirations SET note = ?, updated_at = ? WHERE id = ?",
                (clean, now, int(row["id"])))
        return len(rows)

    def _row_signature(self, rows) -> str:
        items = []
        for row in rows or []:
            d = dict(row) if not isinstance(row, dict) else row
            items.append("|".join([
                str(d.get("upc") or ""),
                str(d.get("expiration_date") or ""),
                str(int(d.get("quantity") or 0)),
                normalize_location(d.get("location")),
                normalize_entry_mode(d.get("entry_mode")),
                str(int(d.get("thrown_away") or 0)),
                str(d.get("source_db") or ""),
            ]))
        return "||".join(sorted(items))

    def _restore_entry_snapshot_locked(self, snapshot: dict,
                                       mark_restore: bool | None = None) -> dict:
        """Insert/replace a snapshot row; queue a cloud restore when needed."""
        if not isinstance(snapshot, dict):
            raise ValueError("Invalid entry snapshot.")
        cols_avail = {r[1] for r in self.conn.execute(
            "PRAGMA table_info(expirations)").fetchall()}
        snap = dict(snapshot)
        snap["location"] = normalize_location(snap.get("location"))
        now = now_iso()
        snap["updated_at"] = now
        if mark_restore is None:
            mark_restore = bool(int(snap.get("cloud_id") or 0))
        snap["cloud_restore_pending"] = 1 if mark_restore else 0
        cols = [c for c in snap.keys() if c in cols_avail]
        if "upc" not in cols:
            raise ValueError("Entry snapshot is missing upc.")
        vals = [snap.get(c) for c in cols]
        self.conn.execute(
            f"INSERT OR REPLACE INTO expirations ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' for _ in cols)})", vals)
        client_key = str(snap.get("client_key") or "").strip()
        cloud_id = snap.get("cloud_id")
        if client_key:
            self.conn.execute(
                "DELETE FROM sync_deleted WHERE client_key = ?", (client_key,))
        if cloud_id:
            self.conn.execute(
                "DELETE FROM sync_deleted WHERE cloud_id = ?", (int(cloud_id),))
        self._drop_trash_for_snapshot_locked(snap)
        self._mark_dirty_locked()
        self.conn.commit()
        return self.get_entry(snap.get("id")) or {}

    def undo_history_entry(self, history_id: int, username: str | None = None) -> tuple[bool, str]:
        """Selectively undo one recent spoilage edit belonging to this user."""
        username = (username or self.history_username()).strip().lower()
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM edit_history WHERE id = ? AND username = ?",
                (int(history_id), username),
            ).fetchone()
            if row is None:
                return False, "That edit is no longer available to undo (it may already be undone)."
            entry = dict(row)

            def parse(raw):
                if not raw:
                    return None
                try:
                    return json.loads(raw)
                except ValueError:
                    return None

            before = parse(entry.get("before_json"))
            after = parse(entry.get("after_json"))
            try:
                changes = json.loads(entry.get("changes_json") or "{}") or {}
            except ValueError:
                changes = {}
            action = str(entry.get("action") or "")
            target = str(entry.get("target") or "")

            if action in ("inventory-check", "audit-stock", "inventory-override"):
                before_map = before if isinstance(before, dict) else {}
                after_map = after if isinstance(after, dict) else {}
                upc = str(before_map.get("upc") or after_map.get("upc") or target)
                exp_date = str(before_map.get("expiration_date")
                               or after_map.get("expiration_date") or "")
                location = normalize_location(before_map.get("location")
                                              or after_map.get("location"))
                before_rows = before_map.get("rows") if isinstance(before_map.get("rows"), list) else []
                after_rows = after_map.get("rows") if isinstance(after_map.get("rows"), list) else []
                if action == "inventory-override":
                    current_rows = self.conn.execute(
                        "SELECT * FROM expirations WHERE upc = ? "
                        "ORDER BY expiration_date ASC, id ASC", (upc,)).fetchall()
                    rows_label = "all locations"
                elif exp_date:
                    current_rows = self._date_rows_locked(upc, exp_date)
                    rows_label = f"expires {exp_date}"
                else:
                    current_rows = self._location_rows_locked(upc, location)
                    rows_label = location
                kind_label = ("inventory check" if action == "inventory-check"
                              else "stock audit" if action == "audit-stock"
                              else "inventory override")
                if self._row_signature(current_rows) != self._row_signature(after_rows):
                    return False, (f"Cannot undo this {kind_label}: stock for UPC {upc} "
                                   f"({rows_label}) changed afterwards. Undo the newer edit(s) first.")
                now = now_iso()
                for cur in current_rows:
                    self._add_tombstone_locked(cur)
                    self.conn.execute(
                        "DELETE FROM expirations WHERE id = ?", (int(cur["id"]),))
                for snap in before_rows:
                    if isinstance(snap, dict):
                        self._restore_entry_snapshot_locked(
                            snap, mark_restore=bool(int(snap.get("cloud_id") or 0)))
                self._mark_dirty_locked()
                self.conn.commit()
                msg = f"Undid: {entry.get('summary') or action}."
            elif action == "note-edit":
                before_map = before if isinstance(before, dict) else {}
                after_map = after if isinstance(after, dict) else {}
                upc = str(before_map.get("upc") or after_map.get("upc") or target)
                exp_date = str(before_map.get("expiration_date")
                               or after_map.get("expiration_date") or "")
                if not upc or not exp_date:
                    return False, "Cannot undo this note edit: history is missing the entry key."
                before_note = normalize_note(before_map.get("note"))
                after_note = normalize_note(after_map.get("note"))
                rows = self._date_rows_locked(upc, exp_date)
                current_note = combine_notes(r["note"] for r in rows)
                if current_note != after_note:
                    return False, ("Cannot undo this note edit: the note is now "
                                   f"{self._history_value_text(current_note)} "
                                   f"(was {self._history_value_text(after_note)}). "
                                   "Undo the newer edit(s) first.")
                self._set_group_note_locked(upc, exp_date, before_note)
                self._mark_dirty_locked()
                self.conn.commit()
                msg = f"Undid: {entry.get('summary') or action}."
            elif before is None:
                entry_id = int((after or {}).get("id") or target)
                current = self._entry_snapshot(self.get_entry(entry_id))
                if current is None:
                    return False, (f"Cannot undo this addition: entry #{entry_id} is no longer "
                                   "in the store. Undo the newer change first.")
                conflicts = []
                for field in self.HISTORY_ENTRY_FIELDS:
                    if field not in (after or {}):
                        continue
                    if not self._history_values_equal(field, current.get(field), (after or {}).get(field)):
                        conflicts.append(
                            f"{self._history_label(field)} is now {self._history_value_text(current.get(field))} "
                            f"(was {self._history_value_text((after or {}).get(field))})")
                if conflicts:
                    return False, ("Cannot undo this addition: " + "; ".join(conflicts[:4]) +
                                   " changed later. Undo the newer edit(s) first.")
                if not self.delete_entry(entry_id, history=False):
                    return False, f"Could not remove entry #{entry_id}."
                msg = f"Undid: {entry.get('summary') or action}."
            elif after is None:
                entry_id = int(before.get("id") or target)
                if self.get_entry(entry_id) is not None:
                    return False, (f"Cannot undo this deletion: entry #{entry_id} already exists. "
                                   "Undo the newer addition first.")
                client_key = str(before.get("client_key") or "").strip()
                if client_key:
                    clash = self.conn.execute(
                        "SELECT id FROM expirations WHERE client_key = ?",
                        (client_key,)).fetchone()
                    if clash is not None:
                        return False, (f"Cannot undo this deletion: another entry already uses "
                                       f"the deleted entry's sync key.")
                try:
                    self._restore_entry_snapshot_locked(
                        before, mark_restore=bool(int(before.get("cloud_id") or 0)))
                except ValueError as exc:
                    return False, f"Cannot undo this deletion: {exc}"
                msg = f"Undid: {entry.get('summary') or action}."
            else:
                entry_id = int((after or {}).get("id") or target)
                current = self._entry_snapshot(self.get_entry(entry_id))
                if current is None:
                    return False, (f"Cannot undo this edit: entry #{entry_id} is no longer "
                                   "in the store. Undo the newer deletion first.")
                fields = [f for f in changes.keys()
                          if f in ("expiration_date", "quantity", "location",
                                   "thrown_away", "note")]
                if not fields:
                    return False, "This history entry has no reversible field changes."
                conflicts = []
                for field in fields:
                    change = changes.get(field) or {}
                    recorded_after = change.get("after")
                    if not self._history_values_equal(field, current.get(field), recorded_after):
                        conflicts.append(
                            f"{self._history_label(field)} is now {self._history_value_text(current.get(field))} "
                            f"(was {self._history_value_text(recorded_after)})")
                if conflicts:
                    return False, ("Cannot undo this edit: " + "; ".join(conflicts[:4]) +
                                   " changed later. Undo the newer edit(s) first.")
                restore = {}
                for field in fields:
                    change = changes.get(field) or {}
                    before_value = change.get("before")
                    if not self._history_values_equal(field, current.get(field), before_value):
                        restore[field] = before_value
                next_qty = int(restore.get("quantity", current.get("quantity") or 0))
                next_thrown = int(restore.get("thrown_away", current.get("thrown_away") or 0))
                if next_thrown > next_qty:
                    return False, (f"Cannot undo this edit: restoring would set thrown-away units "
                                   f"({next_thrown}) above the entry's units ({next_qty}).")
                if restore:
                    try:
                        self.update_entry(
                            entry_id,
                            expiration_date=restore.get("expiration_date"),
                            quantity=restore.get("quantity"),
                            location=restore.get("location"),
                            thrown_away=restore.get("thrown_away"),
                            note=restore.get("note"),
                            history=False,
                        )
                    except ValueError as exc:
                        return False, f"Cannot undo this edit: {exc}"
                msg = f"Undid: {entry.get('summary') or action}."
            self.conn.execute("DELETE FROM edit_history WHERE id = ?", (int(history_id),))
            self.conn.commit()
        return True, msg

    def undo_history_entries(self, history_ids, username: str | None = None) -> tuple[bool, str]:
        """Undo several selected spoilage history entries newest-first."""
        ordered = sorted({int(h) for h in history_ids if str(h).strip()}, reverse=True)
        if not ordered:
            return False, "Select at least one edit to undo."
        succeeded = 0
        message = ""
        for history_id in ordered:
            ok, msg = self.undo_history_entry(history_id, username)
            if not ok:
                if succeeded:
                    return False, (f"Undid {succeeded} of {len(ordered)} selected change(s). "
                                   f"{msg}")
                return False, msg
            succeeded += 1
            message = msg
        if len(ordered) == 1:
            return True, message
        return True, f"Undid {succeeded} selected change(s)."

    def list_sync_deleted(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT client_key, cloud_id, deleted_at FROM sync_deleted "
                "ORDER BY deleted_at ASC").fetchall()
        return [dict(r) for r in rows]

    def clear_sync_deleted(self, keys: list[str] | None = None) -> None:
        with self._lock:
            if keys is None:
                self.conn.execute("DELETE FROM sync_deleted")
            else:
                for key in keys:
                    self.conn.execute(
                        "DELETE FROM sync_deleted WHERE client_key = ?",
                        (str(key),))
            self.conn.commit()

    def _add_tombstone_locked(self, row) -> None:
        """Remember a locally deleted entry so its cloud row is removed too."""
        key = (row["client_key"] if "client_key" in row.keys() else "") or ""
        cloud_id = None
        if "cloud_id" in row.keys() and row["cloud_id"] is not None:
            try:
                cloud_id = int(row["cloud_id"])
            except (TypeError, ValueError):
                cloud_id = None
        if not key and not cloud_id:
            return
        if not key:
            key = f"cloud:{cloud_id}"
        self.conn.execute(
            """INSERT INTO sync_deleted(client_key, cloud_id, deleted_at)
               VALUES (?, ?, ?)
               ON CONFLICT(client_key) DO UPDATE SET
                   cloud_id = excluded.cloud_id,
                   deleted_at = excluded.deleted_at""",
            (key, cloud_id, now_iso()))

    def apply_cloud_entry(self, cloud: dict,
                          guard: dict | None = None) -> dict:
        """Upsert one D1 entry into the local DB (no GitHub dirty flag).

        ``guard`` maps local id -> (updated_at, cloud_rev) captured before the
        sync HTTP request; if a row changed locally while the request was in
        flight it is skipped so concurrent desktop edits are never clobbered.
        Returns {'id', 'status'} where status is inserted|updated|synced|skipped.
        """
        cloud = cloud or {}
        cloud_id = int(cloud.get("id") or 0)
        fields = {
            "upc": normalize_code(str(cloud.get("upc") or "")),
            "expiration_date": str(cloud.get("expiration_date") or ""),
            "quantity": int(cloud.get("quantity") or 0),
            "source_db": str(cloud.get("source_db") or ""),
            "location": normalize_location(cloud.get("location")),
            "entry_mode": normalize_entry_mode(cloud.get("entry_mode")),
            "thrown_away": int(cloud.get("thrown_away") or 0),
            "note": normalize_note(cloud.get("note")),
            "short_dated": int(cloud.get("short_dated") or 0),
            "recorded_at": str(cloud.get("recorded_at") or ""),
            "updated_at": str(cloud.get("updated_at") or ""),
        }
        cloud_rev = int(cloud.get("rev") or 0)
        client_key = str(cloud.get("client_key") or "").strip()
        base_json = json.dumps({
            "expiration_date": fields["expiration_date"],
            "quantity": fields["quantity"],
            "location": fields["location"],
            "entry_mode": fields["entry_mode"],
            "thrown_away": fields["thrown_away"],
            "source_db": fields["source_db"],
            "note": fields["note"],
            "short_dated": fields["short_dated"],
        }, sort_keys=True)
        now_local = now_iso()
        with self._lock:
            row = None
            if cloud_id > 0:
                row = self.conn.execute(
                    "SELECT * FROM expirations WHERE cloud_id = ?",
                    (cloud_id,)).fetchone()
            if row is None and client_key:
                row = self.conn.execute(
                    "SELECT * FROM expirations WHERE client_key = ?",
                    (client_key,)).fetchone()
            if row is not None:
                local_id = int(row["id"])
                if guard and local_id in guard:
                    old_up, old_rev = guard[local_id]
                    if (str(row["updated_at"] or "") != old_up
                            or int(row["cloud_rev"] or 0) != int(old_rev or 0)):
                        return {"id": local_id, "status": "skipped"}
                changed = any(
                    (normalize_location(row[f] if f != "source_db" else row[f])
                     if f == "location" else
                     (int(row[f] or 0) if f in ("quantity", "thrown_away", "short_dated")
                     else str(row[f] or "")))
                       != (fields[f] if f != "location" else normalize_location(fields[f]))
                     for f in ("upc", "expiration_date", "quantity", "source_db",
                               "location", "entry_mode", "thrown_away", "note", "short_dated")
                )
                new_key = client_key or (row["client_key"] or f"cloud:{cloud_id}")
                self.conn.execute(
                    """UPDATE expirations SET
                           upc = ?, expiration_date = ?, quantity = ?, source_db = ?,
                           location = ?, entry_mode = ?, thrown_away = ?, note = ?,
                           short_dated = ?, recorded_at = ?, updated_at = ?,
                           client_key = ?, cloud_id = ?, cloud_rev = ?,
                           cloud_synced_at = ?, cloud_synced_local_at = ?,
                           cloud_base_json = ?, cloud_restore_pending = 0
                       WHERE id = ?""",
                    (fields["upc"], fields["expiration_date"], fields["quantity"],
                     fields["source_db"], fields["location"], fields["entry_mode"],
                     fields["thrown_away"], fields["note"], fields["short_dated"],
                     fields["recorded_at"], fields["updated_at"],
                     new_key, cloud_id if cloud_id > 0 else row["cloud_id"],
                     cloud_rev, fields["updated_at"] or now_local, now_local,
                     base_json, local_id))
                self._drop_trash_for_keys_locked(
                    str(new_key or ""), cloud_id if cloud_id > 0 else None, local_id)
                self.conn.commit()
                return {"id": local_id, "status": "updated" if changed else "synced"}
            new_key = client_key or f"cloud:{cloud_id}"
            cur = self.conn.execute(
                """INSERT INTO expirations
                   (upc, expiration_date, quantity, source_db, location,
                    entry_mode, thrown_away, note, short_dated, recorded_at, updated_at,
                    client_key, cloud_id, cloud_rev, cloud_synced_at,
                    cloud_synced_local_at, cloud_base_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (fields["upc"], fields["expiration_date"], fields["quantity"],
                 fields["source_db"], fields["location"], fields["entry_mode"],
                 fields["thrown_away"], fields["note"], fields["short_dated"],
                 fields["recorded_at"] or now_local,
                 fields["updated_at"] or now_local, new_key,
                 cloud_id if cloud_id > 0 else None, cloud_rev,
                 fields["updated_at"] or now_local, now_local, base_json))
            local_id = int(cur.lastrowid)
            self._drop_trash_for_keys_locked(
                str(new_key or ""), cloud_id if cloud_id > 0 else None, local_id)
            self.conn.commit()
            return {"id": local_id, "status": "inserted"}

    def remove_cloud_deleted(self, cloud_id=None, client_key=None,
                             deleted_at=None) -> bool:
        """Apply a cloud-side tombstone to the local row.

        A tombstone carrying ``deleted_at`` (an explicit web delete) moves the
        local row's snapshot into Trash for 14-day restore instead of dropping
        it immediately.  Rows awaiting an explicit undo-restore are left in
        place so the next sync can send `restore: true`.
        """
        with self._lock:
            row = None
            if cloud_id:
                row = self.conn.execute(
                    "SELECT * FROM expirations WHERE cloud_id = ?",
                    (int(cloud_id),)).fetchone()
            if row is None and client_key:
                row = self.conn.execute(
                    "SELECT * FROM expirations WHERE client_key = ?",
                    (str(client_key),)).fetchone()
            if row is None:
                return False
            if int(row["cloud_restore_pending"] or 0):
                return False
            stamp = str(deleted_at or "").strip()
            if stamp:
                self._add_trash_locked(row, deleted_at=stamp)
            self.conn.execute(
                "DELETE FROM expirations WHERE id = ?", (int(row["id"]),))
            self.conn.commit()
            return True

    # -- validation helpers ---------------------------------------------
    @staticmethod
    def _check_upc(upc) -> str:
        s = normalize_code(str(upc if upc is not None else ""))
        if not s:
            raise ValueError("No UPC/EAN given.")
        if not s.isdigit():
            raise ValueError("UPC/EAN must contain digits only.")
        return s

    # -- writes -----------------------------------------------------------
    def add_entry(self, upc: str, expiration_date: str, quantity,
                  source_db: str = "", today: date | None = None,
                  location: str = DEFAULT_LOCATION,
                  entry_mode: str = "delivery", note: str = "",
                  history: bool = True) -> dict:
        """Record one delivery/incoming batch: expiration date + units.

        Delivery mode automatically adds this quantity to the product's
        current stock total; ``location`` is shelf/backstock (default
        backstock).
        """
        upc = self._check_upc(upc)
        exp = parse_date_input(expiration_date, today=today)
        qty = parse_quantity(quantity)
        loc = normalize_location(location)
        clean_note = normalize_note(note)
        mode = str(entry_mode or "delivery").strip().lower()
        if mode not in ENTRY_MODES:
            mode = "delivery"
        now = now_iso()
        short_flag = 1 if (mode == "delivery" and is_short_dated(exp, today=today)) else 0
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO expirations
                   (upc, expiration_date, quantity, source_db, location,
                    entry_mode, thrown_away, note, short_dated, client_key,
                    recorded_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)""",
                (upc, exp, qty, (source_db or "").strip(), loc, mode,
                 clean_note, short_flag, f"desk-{uuid.uuid4().hex}", now, now))
            self._mark_dirty_locked()
            self.conn.commit()
            entry_id = cur.lastrowid
            after = self._entry_snapshot(self.conn.execute(
                "SELECT * FROM expirations WHERE id = ?", (entry_id,)).fetchone())
            if history and after is not None:
                self._record_history_locked(
                    "add", entry_id,
                    self._spoilage_history_summary("add", None, after, {}, entry_id),
                    None, after, {},
                )
        return self.get_entry(entry_id) or {}

    def add_delivery_entry(self, upc: str, expiration_date: str,
                           shelf_quantity, backstock_quantity,
                           source_db: str = "", today: date | None = None,
                           note: str = "", history: bool = True) -> list[dict]:
        """Record one delivery split across shelf and backstock lots.

        Both fields are entered together; blank fields count as 0 and at least
        one must be greater than zero. One expiration-date lot is created for
        each location with a positive count, all in the same transaction.
        """
        upc = self._check_upc(upc)
        exp = parse_date_input(expiration_date, today=today)
        shelf_qty = parse_split_quantity(shelf_quantity, "Shelf stock")
        back_qty = parse_split_quantity(backstock_quantity, "Backstock")
        if shelf_qty + back_qty <= 0:
            raise ValueError(
                "Enter shelf stock or backstock units (at least one must be more than 0).")
        clean_note = normalize_note(note)
        short_flag = 1 if is_short_dated(exp, today=today) else 0
        now = now_iso()
        with self._lock:
            ids = []
            for loc, qty in (("shelf", shelf_qty), ("backstock", back_qty)):
                if qty <= 0:
                    continue
                cur = self.conn.execute(
                    """INSERT INTO expirations
                       (upc, expiration_date, quantity, source_db, location,
                        entry_mode, thrown_away, note, short_dated, client_key,
                        recorded_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'delivery', 0, ?, ?, ?, ?, ?)""",
                    (upc, exp, qty, (source_db or "").strip(), loc,
                     clean_note, short_flag, f"desk-{uuid.uuid4().hex}", now, now))
                ids.append(cur.lastrowid)
            self._mark_dirty_locked()
            self.conn.commit()
            entries = []
            for entry_id in ids:
                after = self._entry_snapshot(self.conn.execute(
                    "SELECT * FROM expirations WHERE id = ?", (entry_id,)).fetchone())
                entries.append(after)
                if history and after is not None:
                    self._record_history_locked(
                        "add", entry_id,
                        self._spoilage_history_summary("add", None, after, {}, entry_id),
                        None, after, {},
                    )
        return [self.get_entry(i) or {} for i in ids]

    def update_entry(self, entry_id: int, expiration_date=None,
                     quantity=None, today: date | None = None,
                     location=None, thrown_away=None, note=None,
                     history: bool = True) -> dict | None:
        """Change date, stock, location and/or thrown-away units of an entry.

        ``thrown_away`` is the absolute number of units thrown away (0 clears
        the thrown/strikethrough mark; cannot exceed the entry's units).
        Returns the updated row, or None when the entry does not exist.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM expirations WHERE id = ?",
                (int(entry_id),)).fetchone()
            if row is None:
                return None
            before = self._entry_snapshot(row)
            updates: dict = {}
            if expiration_date is not None:
                updates["expiration_date"] = parse_date_input(
                    expiration_date, today=today)
            if quantity is not None:
                updates["quantity"] = parse_quantity(quantity)
            if location is not None:
                updates["location"] = normalize_location(location)
            if thrown_away is not None:
                updates["thrown_away"] = parse_quantity(thrown_away)
            if note is not None:
                updates["note"] = normalize_note(note)
            next_qty = updates.get("quantity", int(row["quantity"] or 0))
            next_thrown = updates.get(
                "thrown_away", int(row["thrown_away"] or 0))
            if next_thrown > next_qty:
                raise ValueError(
                    "Thrown away units cannot exceed the entry's units "
                    f"({next_qty}).")
            if updates:
                updates["updated_at"] = now_iso()
                sets = ", ".join(f"{col} = ?" for col in updates)
                self.conn.execute(
                    f"UPDATE expirations SET {sets} WHERE id = ?",
                    [*updates.values(), int(entry_id)])
                self._mark_dirty_locked()
                self.conn.commit()
                if history and before is not None:
                    after = self._entry_snapshot(self.conn.execute(
                        "SELECT * FROM expirations WHERE id = ?",
                        (int(entry_id),)).fetchone())
                    if after is not None:
                        changes = self._entry_changes(
                            before, after,
                            [k for k in updates if k != "updated_at"])
                        if changes:
                            changed_keys = set(changes.keys())
                            if changed_keys == {"thrown_away"}:
                                action = "throw-away"
                            elif changed_keys == {"note"}:
                                action = "note-edit"
                            else:
                                action = "edit"
                            self._record_history_locked(
                                action, entry_id,
                                self._spoilage_history_summary(
                                    action, before, after, changes, entry_id),
                                before, after, changes,
                            )
        return self.get_entry(entry_id)

    def replace_count_lots(self, upc: str, location: str,
                           lots: list[dict], source_db: str = "",
                           today: date | None = None,
                           history: bool = True) -> list[dict]:
        """Inventory check: replace counted lots for (upc, location).

        Existing entries for this product at this location are removed and
        the counted expiration-date/unit lots are inserted atomically.  A new
        ``backstock`` check also clears legacy rows that had no location.
        Empty ``lots`` means zero stock at this location (clears it).
        """
        upc = self._check_upc(upc)
        loc = normalize_location(location)
        clean: list[tuple[str, int]] = []
        for lot in lots or []:
            exp = parse_date_input(lot.get("expiration_date"), today=today)
            qty = parse_quantity(lot.get("quantity"))
            if qty > 0:
                clean.append((exp, qty))
        clean.sort(key=lambda item: item[0])
        now = now_iso()
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM expirations WHERE upc = ? AND "
                "COALESCE(entry_mode, 'delivery') != 'spoilage' AND "
                "(location = ? OR location = '' OR location IS NULL)"
                if loc == "backstock" else
                "SELECT * FROM expirations WHERE upc = ? AND "
                "COALESCE(entry_mode, 'delivery') != 'spoilage' AND location = ?",
                (upc, loc)).fetchall()
            before_rows = [self._entry_snapshot(r) for r in rows]
            notes_by_date = {}
            for row in rows:
                exp_key = str(row["expiration_date"] or "")
                notes_by_date[exp_key] = combine_notes(
                    [notes_by_date.get(exp_key, ""), row["note"]])
            for row in rows:
                self._add_tombstone_locked(row)
            if loc == "backstock":
                self.conn.execute(
                    "DELETE FROM expirations WHERE upc = ? AND "
                    "COALESCE(entry_mode, 'delivery') != 'spoilage' AND "
                    "(location = ? OR location = '' OR location IS NULL)",
                    (upc, loc))
            else:
                self.conn.execute(
                    "DELETE FROM expirations WHERE upc = ? AND "
                    "COALESCE(entry_mode, 'delivery') != 'spoilage' AND location = ?",
                    (upc, loc))
            for exp, qty in clean:
                self.conn.execute(
                    """INSERT INTO expirations
                       (upc, expiration_date, quantity, source_db, location,
                        entry_mode, note, client_key, recorded_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'inventory', ?, ?, ?, ?)""",
                    (upc, exp, qty, (source_db or "").strip(), loc,
                     notes_by_date.get(exp, ""),
                     f"desk-{uuid.uuid4().hex}", now, now))
            self._mark_dirty_locked()
            after_rows = [self._entry_snapshot(r)
                          for r in self._location_rows_locked(upc, loc)
                          if normalize_entry_mode(r["entry_mode"] if "entry_mode" in r.keys() else "")
                          != "spoilage"]
            self.conn.commit()
            if history:
                before_units = sum(int(r.get("quantity") or 0) for r in before_rows if r)
                after_units = sum(int(r.get("quantity") or 0) for r in after_rows if r)
                self._record_history_locked(
                    "inventory-check", upc,
                    f"Inventory check ({loc}) · UPC {upc} — {before_units} → {after_units} "
                    f"unit(s) across {len(before_rows)} → {len(after_rows)} lot(s)",
                    {"upc": upc, "location": loc, "rows": before_rows},
                    {"upc": upc, "location": loc, "rows": after_rows},
                    {
                        "location": {"before": loc, "after": loc},
                        "units": {"before": before_units, "after": after_units},
                        "count": {"before": len(before_rows), "after": len(after_rows)},
                    },
                )
        return [r for r in self.list_entries() if r["upc"] == upc]

    def apply_inventory_override(self, upc: str, shelf, backstock,
                                 source_db: str = "",
                                 actor: str = "Inventory override",
                                 create: bool = False,
                                 history: bool = True) -> dict:
        """Align Spoilage Tracker lot stock with a Barcode Inventory override.

        Existing lots keep their expiration dates and notes: reductions consume
        the soonest-expiring lots first (FIFO), increases extend the latest-
        expiring lot in that location (or create a lot dated from the newest
        existing lot).  When the UPC has no lots yet, ``create=True`` makes a
        placeholder lot dated ``9999-12-31`` (note asks to verify the expiry)
        so the spoilage stock matches the overridden inventory total.  Deleted
        lots get tombstones for desktop<->D1 sync; new lots get stable client
        keys; the local store is marked dirty for the next cloud sync.
        """
        code = self._check_upc(upc)
        shelf_target = max(0, int(shelf or 0))
        back_target = max(0, int(backstock or 0))
        now = now_iso()
        with self._lock:
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(expirations)")}
            active_clause = " AND COALESCE(deleted, 0) = 0" if "deleted" in cols else ""
            raw_rows = self.conn.execute(
                "SELECT * FROM expirations WHERE upc = ?" + active_clause +
                " ORDER BY expiration_date ASC, id ASC", (code,)).fetchall()
            # ``entry_mode='spoilage'`` rows are informational thrown-away
            # markers for CoPOS daily movement; they never carry remaining
            # stock and must not take part in stock overrides.
            rows = [r for r in raw_rows
                    if normalize_entry_mode(r["entry_mode"] if "entry_mode" in r.keys() else "")
                    != "spoilage"]
            had_rows = bool(rows)
            before_rows = [self._entry_snapshot(r) for r in rows]
            before_totals = self._stock_totals_from_rows(before_rows)
            if not had_rows and not create:
                return {
                    "ok": True, "changed": False, "skipped": True, "upc": code,
                    "before": before_totals,
                    "after": {"shelf": 0, "backstock": 0, "total": 0},
                    "shelf": 0, "backstock": 0, "total": 0,
                    "created": 0, "updated": 0, "deleted": 0,
                    "reason": "not tracked in Spoilage Tracker",
                }
            changed = False
            created = updated = deleted = 0
            targets = {"shelf": shelf_target, "backstock": back_target}
            if not had_rows:
                for loc in ("shelf", "backstock"):
                    tgt = targets[loc]
                    if tgt <= 0:
                        continue
                    self.conn.execute(
                        """INSERT INTO expirations
                           (upc, expiration_date, quantity, source_db, location,
                            entry_mode, thrown_away, note, client_key,
                            recorded_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, 'inventory', 0, ?, ?, ?, ?)""",
                        (code, UNKNOWN_EXPIRY_DATE, tgt,
                         (source_db or "").strip(), loc,
                         INVENTORY_OVERRIDE_NOTE,
                         f"desk-{uuid.uuid4().hex}", now, now))
                    created += 1
                    changed = True
            else:
                for loc in ("shelf", "backstock"):
                    loc_rows = [r for r in rows
                                if normalize_location(
                                    r["location"] if "location" in r.keys()
                                    else "") == loc]
                    loc_rows.sort(key=lambda r: (
                        str(r["expiration_date"] or ""), int(r["id"])))
                    current = sum(
                        max(0, int(r["quantity"] or 0)
                            - int(r["thrown_away"] or 0))
                        for r in loc_rows)
                    target = targets[loc]
                    if current > target:
                        delta = current - target
                        for row in loc_rows:
                            if delta <= 0:
                                break
                            qty = int(row["quantity"] or 0)
                            thrown = int(row["thrown_away"] or 0)
                            rem = max(0, qty - thrown)
                            take = min(rem, delta)
                            if take <= 0:
                                continue
                            new_rem = rem - take
                            delta -= take
                            if new_rem <= 0:
                                self._add_tombstone_locked(row)
                                self.conn.execute(
                                    "DELETE FROM expirations WHERE id = ?",
                                    (int(row["id"]),))
                                deleted += 1
                            else:
                                self.conn.execute(
                                    "UPDATE expirations SET quantity = ?, "
                                    "updated_at = ? WHERE id = ?",
                                    (thrown + new_rem, now, int(row["id"])))
                                updated += 1
                            changed = True
                    elif current < target:
                        delta = target - current
                        if loc_rows:
                            pivot = loc_rows[-1]
                            qty = int(pivot["quantity"] or 0)
                            self.conn.execute(
                                "UPDATE expirations SET quantity = ?, "
                                "updated_at = ? WHERE id = ?",
                                (qty + delta, now, int(pivot["id"])))
                            updated += 1
                            changed = True
                        else:
                            donor_rows = sorted(
                                rows,
                                key=lambda r: (str(r["expiration_date"] or ""),
                                               int(r["id"])),
                                reverse=True)
                            donor = donor_rows[0] if donor_rows else None
                            exp = (str(donor["expiration_date"])
                                   if donor else UNKNOWN_EXPIRY_DATE)
                            note = (str(donor["note"] or "")
                                    if donor else INVENTORY_OVERRIDE_NOTE)
                            src = (str(donor["source_db"] or "")
                                   if donor and donor["source_db"]
                                   else (source_db or "").strip())
                            self.conn.execute(
                                """INSERT INTO expirations
                                   (upc, expiration_date, quantity, source_db,
                                    location, entry_mode, thrown_away, note,
                                    client_key, recorded_at, updated_at)
                                   VALUES (?, ?, ?, ?, ?, 'inventory', 0, ?, ?, ?, ?)""",
                                (code, exp, delta, src, loc, note,
                                 f"desk-{uuid.uuid4().hex}", now, now))
                            created += 1
                            changed = True
            if changed:
                self._mark_dirty_locked()
                self.conn.commit()
            after_rows = [self._entry_snapshot(r) for r in self.conn.execute(
                "SELECT * FROM expirations WHERE upc = ?" + active_clause +
                " ORDER BY expiration_date ASC, id ASC", (code,)).fetchall()
                if normalize_entry_mode(r["entry_mode"] if "entry_mode" in r.keys() else "")
                != "spoilage"]
            after_totals = self._stock_totals_from_rows(after_rows)
            if changed and history:
                summary = (
                    f"Inventory override · UPC {code} — "
                    f"Shelf {before_totals['shelf']} → {after_totals['shelf']} · "
                    f"Backstock {before_totals['backstock']} → "
                    f"{after_totals['backstock']} (total "
                    f"{before_totals['total']} → {after_totals['total']} units)"
                )
                self._record_history_locked(
                    "inventory-override", code, summary,
                    {"upc": code, "rows": before_rows,
                     "shelf": before_totals["shelf"],
                     "backstock": before_totals["backstock"]},
                    {"upc": code, "rows": after_rows,
                     "shelf": after_totals["shelf"],
                     "backstock": after_totals["backstock"]},
                    {
                        "shelf": {"before": before_totals["shelf"],
                                  "after": after_totals["shelf"]},
                        "backstock": {"before": before_totals["backstock"],
                                      "after": after_totals["backstock"]},
                        "total": {"before": before_totals["total"],
                                  "after": after_totals["total"]},
                    })
            return {
                "ok": True, "changed": changed, "skipped": False, "upc": code,
                "before": before_totals, "after": after_totals,
                "shelf": after_totals["shelf"],
                "backstock": after_totals["backstock"],
                "total": after_totals["total"],
                "created": created, "updated": updated, "deleted": deleted,
                "actor": str(actor or "Inventory override"),
            }

    def set_entry_note(self, upc: str, expiration_date: str, note,
                       today: date | None = None,
                       history: bool = True) -> list[dict]:
        """Set the shared worker/manager note for a product + expiration lot."""
        upc = self._check_upc(upc)
        exp = parse_date_input(expiration_date, today=today)
        clean = normalize_note(note)
        with self._lock:
            rows = self._date_rows_locked(upc, exp)
            if not rows:
                return []
            before_rows = [self._entry_snapshot(r) for r in rows]
            before_note = combine_notes(r["note"] for r in rows)
            if before_note == clean:
                return before_rows
            self._set_group_note_locked(upc, exp, clean)
            self._mark_dirty_locked()
            self.conn.commit()
            after_rows = [self._entry_snapshot(r)
                          for r in self._date_rows_locked(upc, exp)]
            if history:
                target = f"{upc}|{exp}"
                summary = (f"Note edited on UPC {upc} (expires {exp}): "
                           f"{self._history_value_text(before_note)} → "
                           f"{self._history_value_text(clean)}")
                before = {"upc": upc, "expiration_date": exp,
                          "note": before_note, "rows": before_rows}
                after = {"upc": upc, "expiration_date": exp,
                         "note": clean, "rows": after_rows}
                self._record_history_locked(
                    "note-edit", target, summary, before, after,
                    {"note": {"before": before_note, "after": clean}})
        return after_rows

    @staticmethod
    def _stock_totals_from_rows(rows) -> dict:
        out = {"shelf": 0, "backstock": 0, "total": 0}
        for row in rows or []:
            if normalize_entry_mode(row.get("entry_mode")) == "spoilage":
                continue
            qty = max(0, int(row.get("quantity") or 0)
                      - int(row.get("thrown_away") or 0))
            loc = normalize_location(row.get("location"))
            out[loc] += qty
            out["total"] += qty
        return out

    def audit_stock(self, upc: str, expiration_date: str, shelf, backstock,
                    source_db: str = "", today: date | None = None,
                    history: bool = True) -> list[dict]:
        """Quick admin recount for one product/expiration date (no wizard).

        Replaces every shelf/backstock lot for that date with the entered
        remaining counts, preserving the shared note and marking the change
        with an ``audit-stock`` history entry (undoable).
        """
        upc = self._check_upc(upc)
        exp = parse_date_input(expiration_date, today=today)
        shelf_qty = parse_quantity(shelf)
        back_qty = parse_quantity(backstock)
        now = now_iso()
        with self._lock:
            rows = [r for r in self._date_rows_locked(upc, exp)
                    if normalize_entry_mode(r["entry_mode"] if "entry_mode" in r.keys() else "")
                    != "spoilage"]
            before_rows = [self._entry_snapshot(r) for r in rows]
            before_totals = self._stock_totals_from_rows(before_rows)
            group_note = combine_notes(r["note"] for r in rows)
            if not source_db:
                for row in rows:
                    if row["source_db"]:
                        source_db = str(row["source_db"])
                        break
            for row in rows:
                self._add_tombstone_locked(row)
            self.conn.execute(
                "DELETE FROM expirations WHERE upc = ? AND expiration_date = ? "
                "AND COALESCE(entry_mode, 'delivery') != 'spoilage'",
                (upc, exp))
            for loc, qty in (("shelf", shelf_qty), ("backstock", back_qty)):
                if qty <= 0:
                    continue
                self.conn.execute(
                    """INSERT INTO expirations
                       (upc, expiration_date, quantity, source_db, location,
                        entry_mode, thrown_away, note, client_key,
                        recorded_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'inventory', 0, ?, ?, ?, ?)""",
                    (upc, exp, qty, (source_db or "").strip(), loc,
                     group_note, f"desk-{uuid.uuid4().hex}", now, now))
            self._mark_dirty_locked()
            self.conn.commit()
            after_rows = [self._entry_snapshot(r)
                          for r in self._date_rows_locked(upc, exp)
                          if normalize_entry_mode(r["entry_mode"] if "entry_mode" in r.keys() else "")
                          != "spoilage"]
            after_totals = self._stock_totals_from_rows(after_rows)
            if history:
                target = f"{upc}|{exp}"
                summary = (
                    f"Stock audit (expires {exp}) · UPC {upc} — "
                    f"Shelf {before_totals['shelf']} → {shelf_qty} · "
                    f"Backstock {before_totals['backstock']} → {back_qty} "
                    f"(total {before_totals['total']} → "
                    f"{shelf_qty + back_qty} units)")
                before = {"upc": upc, "expiration_date": exp,
                          "note": group_note, "rows": before_rows}
                after = {"upc": upc, "expiration_date": exp,
                         "note": group_note, "rows": after_rows}
                self._record_history_locked(
                    "audit-stock", target, summary, before, after,
                    {
                        "shelf": {"before": before_totals["shelf"], "after": shelf_qty},
                        "backstock": {"before": before_totals["backstock"], "after": back_qty},
                        "total": {"before": before_totals["total"],
                                  "after": shelf_qty + back_qty},
                    })
        return after_rows

    def delete_entry(self, entry_id, history: bool = True) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM expirations WHERE id = ?",
                (int(entry_id),)).fetchone()
            if row is None:
                return False
            before = self._entry_snapshot(row)
            self._add_trash_locked(row)
            self._add_tombstone_locked(row)
            cur = self.conn.execute(
                "DELETE FROM expirations WHERE id = ?", (int(entry_id),))
            if cur.rowcount > 0:
                self._mark_dirty_locked()
            self.conn.commit()
            if cur.rowcount > 0 and history and before is not None:
                self._record_history_locked(
                    "delete", entry_id,
                    self._spoilage_history_summary("delete", before, None, {}, entry_id),
                    before, None, {},
                )
            return cur.rowcount > 0

    # -- Trash (deleted entries kept 14 days, restorable) ----------------
    @staticmethod
    def _trash_time(value) -> datetime | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc)

    @classmethod
    def _trash_days_left(cls, deleted_at, now: datetime | None = None) -> int:
        stamp = cls._trash_time(deleted_at)
        if stamp is None:
            return 0
        base = now or datetime.now(timezone.utc)
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        remaining = TRASH_RETENTION_DAYS * 86400 - (base - stamp).total_seconds()
        if remaining <= 0:
            return 0
        return max(1, int((remaining + 86399) // 86400))

    @classmethod
    def _trash_cutoff(cls, now: datetime | None = None,
                      days: int | None = None) -> str:
        base = now or datetime.now(timezone.utc)
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        keep = TRASH_RETENTION_DAYS if days is None else max(0, int(days))
        return (base.astimezone(timezone.utc) - timedelta(days=keep)).isoformat(
            timespec="seconds")

    def _drop_trash_for_keys_locked(self, client_key: str = "",
                                    cloud_id=None, entry_id=None) -> int:
        """Remove matching Trash snapshots (entry active again or replaced)."""
        key = str(client_key or "").strip()
        cid = int(cloud_id) if cloud_id not in (None, "") else 0
        eid = int(entry_id) if entry_id not in (None, "") else 0
        clauses, params = [], []
        if eid > 0:
            clauses.append("entry_id = ?")
            params.append(eid)
        if key:
            clauses.append("client_key = ?")
            params.append(key)
        if cid > 0:
            clauses.append("cloud_id = ?")
            params.append(cid)
        if not clauses:
            return 0
        cur = self.conn.execute(
            "DELETE FROM trash WHERE " + " OR ".join(clauses), params)
        return int(cur.rowcount or 0)

    def _drop_trash_for_snapshot_locked(self, snapshot: dict) -> int:
        if not isinstance(snapshot, dict):
            return 0
        return self._drop_trash_for_keys_locked(
            client_key=str(snapshot.get("client_key") or ""),
            cloud_id=snapshot.get("cloud_id"),
            entry_id=snapshot.get("id"),
        )

    def _add_trash_locked(self, row, deleted_at=None):
        """Store a deleted entry snapshot in Trash (14-day retention)."""
        snap = self._entry_snapshot(row)
        if snap is None:
            return None
        snap = dict(snap)
        snap.pop("deleted_at", None)
        entry_id = int(snap.get("id") or 0)
        key = str(snap.get("client_key") or "").strip()
        cloud_id = snap.get("cloud_id")
        self._drop_trash_for_keys_locked(key, cloud_id, entry_id)
        cur = self.conn.execute(
            "INSERT INTO trash (entry_id, client_key, cloud_id, deleted_at, snapshot_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (entry_id or None, key, int(cloud_id) if cloud_id else None,
             deleted_at or now_iso(),
             json.dumps(snap, ensure_ascii=False, sort_keys=True)))
        return int(cur.lastrowid)

    def purge_expired_trash(self, now: datetime | None = None,
                            days: int | None = None) -> int:
        """Permanently delete Trash snapshots older than 14 days."""
        cutoff = self._trash_cutoff(now=now, days=days)
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM trash WHERE deleted_at <= ?", (cutoff,))
            self.conn.commit()
        return int(cur.rowcount or 0)

    def trash_count(self) -> int:
        self.purge_expired_trash()
        with self._lock:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM trash").fetchone()
        return int(row["n"] if row is not None else 0)

    def trash_deleted_at(self, client_key=None, cloud_id=None) -> str:
        """Deletion timestamp for a matching explicit-delete Trash snapshot."""
        key = str(client_key or "").strip()
        cid = int(cloud_id) if cloud_id not in (None, "") else 0
        clauses, params = [], []
        if key:
            clauses.append("client_key = ?")
            params.append(key)
        if cid > 0:
            clauses.append("cloud_id = ?")
            params.append(cid)
        if not clauses:
            return ""
        with self._lock:
            row = self.conn.execute(
                "SELECT deleted_at FROM trash WHERE " + " OR ".join(clauses) +
                " ORDER BY deleted_at DESC LIMIT 1", params).fetchone()
        return str(row["deleted_at"] or "") if row is not None else ""

    def list_trash(self) -> list[dict]:
        """Trash snapshots newest-deleted first, with retention countdowns."""
        self.purge_expired_trash()
        now = datetime.now(timezone.utc)
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM trash ORDER BY deleted_at DESC, id DESC").fetchall()
        out: list[dict] = []
        for row in rows:
            try:
                snap = json.loads(row["snapshot_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(snap, dict):
                continue
            item = dict(snap)
            item["trash_id"] = int(row["id"])
            item["deleted_at"] = str(row["deleted_at"] or "")
            item["days_left"] = self._trash_days_left(item["deleted_at"], now=now)
            out.append(item)
        return out

    def restore_trash(self, trash_id):
        """Restore one Trash snapshot if it is still within 14 days."""
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM trash WHERE id = ?", (int(trash_id),)).fetchone()
            if row is None:
                return None, "That deleted entry is no longer in Trash."
            stamp = self._trash_time(row["deleted_at"])
            now = datetime.now(timezone.utc)
            if stamp is not None and (now - stamp).total_seconds() >= TRASH_RETENTION_DAYS * 86400:
                self.conn.execute("DELETE FROM trash WHERE id = ?", (int(trash_id),))
                self.conn.commit()
                return None, ("Trash keeps deleted entries for 14 days — "
                              "this one has been permanently removed.")
            try:
                snap = json.loads(row["snapshot_json"] or "{}")
            except (TypeError, ValueError):
                snap = None
            if not isinstance(snap, dict):
                self.conn.execute("DELETE FROM trash WHERE id = ?", (int(trash_id),))
                self.conn.commit()
                return None, "That Trash snapshot is unreadable and was removed."
            entry_id = int(snap.get("id") or 0)
            key = str(snap.get("client_key") or "").strip()
            if entry_id and self.get_entry(entry_id) is not None:
                return None, f"Entry #{entry_id} is already active."
            if key:
                clash = self.conn.execute(
                    "SELECT id FROM expirations WHERE client_key = ? "
                    "AND (? <= 0 OR id != ?)", (key, entry_id, entry_id)).fetchone()
                if clash is not None:
                    return None, "Another active entry already uses this Trash entry's sync key."
            try:
                restored = self._restore_entry_snapshot_locked(
                    snap, mark_restore=bool(snap.get("cloud_id") or key))
            except ValueError as exc:
                return None, f"Could not restore from Trash: {exc}"
            self.conn.execute("DELETE FROM trash WHERE id = ?", (int(trash_id),))
            self.conn.commit()
            return restored, ""

    # -- reads ------------------------------------------------------------
    def get_entry(self, entry_id) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM expirations WHERE id = ?",
                (int(entry_id),)).fetchone()
        return dict(row) if row else None

    def current_stock(self, upc: str, location: str | None = None) -> int:
        """Total units on hand for a product (optionally one location)."""
        upc = self._check_upc(upc)
        rows = self.list_entries()
        loc = None
        if location:
            loc = normalize_location(location)
        total = 0
        for r in rows:
            if r["upc"] != upc:
                continue
            if normalize_entry_mode(r.get("entry_mode")) == "spoilage":
                continue
            row_loc = normalize_location(r.get("location"))
            if loc and row_loc != loc:
                continue
            total += max(0, int(r.get("quantity") or 0)
                         - int(r.get("thrown_away") or 0))
        return total

    def stock_by_location(self, upc: str) -> dict:
        """Return {'total': N, 'shelf': N, 'backstock': N} for remaining stock."""
        upc = self._check_upc(upc)
        out = {"total": 0, "shelf": 0, "backstock": 0}
        for r in self.list_entries():
            if r["upc"] != upc:
                continue
            if normalize_entry_mode(r.get("entry_mode")) == "spoilage":
                continue
            qty = max(0, int(r.get("quantity") or 0)
                      - int(r.get("thrown_away") or 0))
            loc = normalize_location(r.get("location"))
            out[loc] += qty
            out["total"] += qty
        return out

    def list_entries(self, source_db: str | None = None) -> list[dict]:
        """All entries, soonest expiration first; optionally per aisle."""
        with self._lock:
            if source_db:
                rows = self.conn.execute(
                    """SELECT * FROM expirations WHERE source_db = ?
                       ORDER BY expiration_date ASC, id ASC""",
                    (source_db,)).fetchall()
            else:
                rows = self.conn.execute(
                    """SELECT * FROM expirations
                       ORDER BY expiration_date ASC, id ASC""").fetchall()
        return [dict(r) for r in rows]

    def stats(self, today: date | None = None,
              days_ahead: int = SOON_DAYS) -> dict:
        """Totals: entries, units, expiring within days_ahead, expired, today."""
        today = today or date.today()
        rows = self.list_entries()
        units = expiring = expired = due_today = 0
        for r in rows:
            if normalize_entry_mode(r.get("entry_mode")) == "spoilage":
                continue
            units += max(0, int(r["quantity"] or 0)
                         - int(r.get("thrown_away") or 0))
            d = days_until(r["expiration_date"], today)
            if d < 0:
                expired += 1
            if d == 0:
                due_today += 1
            if 0 <= d <= days_ahead:
                expiring += 1
        return {"entries": len(rows), "units": units, "expiring": expiring,
                "expired": expired, "today": due_today}

    # -- meta (sync state / last daily email, etc.) -----------------------
    def _set_meta_locked(self, key: str, value) -> None:
        self.conn.execute(
            """INSERT INTO meta(key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (str(key), str(value)))

    def _mark_dirty_locked(self) -> None:
        """Flag unsynced changes and bump the monotonic revision counter."""
        self._set_meta_locked("dirty", "1")
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = 'revision'").fetchone()
        try:
            rev = int(row["value"]) if row else 0
        except (TypeError, ValueError):
            rev = 0
        self._set_meta_locked("revision", str(rev + 1))

    def get_meta(self, key: str, default=None):
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM meta WHERE key = ?", (str(key),)).fetchone()
        return row["value"] if row is not None else default

    def set_meta(self, key: str, value) -> None:
        with self._lock:
            self._set_meta_locked(key, value)
            self.conn.commit()

    def all_meta(self) -> dict:
        with self._lock:
            rows = self.conn.execute("SELECT key, value FROM meta").fetchall()
        return {r["key"]: r["value"] for r in rows}

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Enriched views, filtering, report and export
# --------------------------------------------------------------------------


def enrich_entry(row: dict, catalog: ReferenceCatalog | None,
                 today: date | None = None) -> dict:
    """Merge one stored entry with its reference product + derived status."""
    today = today or date.today()
    prod = catalog.lookup(row["upc"]) if catalog else None
    label, level = expiry_status(row["expiration_date"], today)
    quantity = int(row["quantity"] or 0)
    thrown_away = int(row.get("thrown_away") or 0)
    remaining = max(0, quantity - thrown_away)
    return {
        "id": int(row["id"]),
        "upc": row["upc"],
        "title": (prod or {}).get("title") or "",
        "brand": (prod or {}).get("brand") or "",
        "category": (prod or {}).get("category") or "",
        "size": (prod or {}).get("size") or "",
        "source_db": row.get("source_db") or (prod or {}).get("source") or "",
        "location": normalize_location(row.get("location")),
        "entry_mode": row.get("entry_mode") or "delivery",
        "thrown_away": thrown_away,
        "short_dated": int(row.get("short_dated") or 0),
        "remaining_quantity": remaining,
        "expiration_date": row["expiration_date"],
        "quantity": quantity,
        "days_until": days_until(row["expiration_date"], today),
        "status": label,
        "level": level,
        "note": normalize_note(row.get("note")),
        "recorded_at": row.get("recorded_at") or "",
        "updated_at": row.get("updated_at") or "",
    }


def is_thrown_away_group(group: dict) -> bool:
    """True when a grouped entry has no remaining stock (fully thrown away).

    Fully thrown-away lots (including daily movement ``entry_mode='spoilage'``
    markers) are hidden from the normal table and isolated by the Thrown away
    quick filter, mirroring the Not found hidden/view state in Barcode Inventory.
    Partially thrown-away lots with stock left stay visible.
    """
    remaining = int((group or {}).get("remaining_quantity") or 0)
    if remaining > 0:
        return False
    if int((group or {}).get("thrown_away") or 0) > 0:
        return True
    for lot in (group or {}).get("lots") or []:
        if normalize_entry_mode((lot or {}).get("entry_mode")) == "spoilage":
            return True
    return False


def trash_entries(store: SpoilageStore, catalog: ReferenceCatalog | None,
                  today: date | None = None) -> list[dict]:
    """Enrich Trash snapshots for the desktop Trash dialogs."""
    today = today or date.today()
    out: list[dict] = []
    for item in store.list_trash():
        snap = {k: v for k, v in item.items()
                if k not in ("trash_id", "deleted_at", "days_left")}
        enriched = enrich_entry(snap, catalog, today)
        enriched["trash_id"] = int(item.get("trash_id") or 0)
        enriched["entry_id"] = int(snap.get("id") or 0)
        enriched["deleted_at"] = str(item.get("deleted_at") or "")
        enriched["days_left"] = int(item.get("days_left") or 0)
        out.append(enriched)
    return out


def group_entries(rows: list[dict]) -> list[dict]:
    """Merge enriched rows by (UPC, expiration date) for the status list.

    Shelf and backstock lots for the same product/date become one listing row
    with both split quantities.  Different expiration dates stay separate so
    a product only shows multiple entries when it has multiple date lots.
    ``lots`` keeps the underlying shelf/backstock rows for details + actions.
    """
    groups: dict[str, dict] = {}
    for row in rows or []:
        upc = str(row.get("upc") or "")
        exp = str(row.get("expiration_date") or "")
        key = f"{upc}|{exp}"
        g = groups.get(key)
        if g is None:
            g = {
                "key": key,
                "id": int(row.get("id") or 0),
                "ids": [],
                "upc": upc,
                "expiration_date": exp,
                "title": row.get("title") or "",
                "brand": row.get("brand") or "",
                "category": row.get("category") or "",
                "size": row.get("size") or "",
                "source_db": row.get("source_db") or "",
                "status": row.get("status") or "",
                "level": row.get("level") or "ok",
                "days_until": row.get("days_until"),
                "lots": [],
                "shelf_rows": [],
                "backstock_rows": [],
                "shelf_quantity": 0, "shelf_thrown": 0, "shelf_remaining": 0,
                "backstock_quantity": 0, "backstock_thrown": 0, "backstock_remaining": 0,
                "quantity": 0, "thrown_away": 0, "remaining_quantity": 0,
                "short_dated": int(row.get("short_dated") or 0),
                "recorded_at": "", "updated_at": "",
                "_note_parts": [],
            }
            groups[key] = g
        for field in ("title", "brand", "category", "size", "source_db"):
            if not g.get(field) and row.get(field):
                g[field] = row[field]
        if not g.get("title") and row.get("title"):
            g["title"] = row["title"]
        if row.get("recorded_at") and str(row["recorded_at"]) > str(g.get("recorded_at") or ""):
            g["recorded_at"] = row["recorded_at"]
        if row.get("updated_at") and str(row["updated_at"]) > str(g.get("updated_at") or ""):
            g["updated_at"] = row["updated_at"]
        if int(row.get("short_dated") or 0):
            g["short_dated"] = 1
        qty = int(row.get("quantity") or 0)
        thrown = int(row.get("thrown_away") or 0)
        remaining = max(0, int(row.get("remaining_quantity", qty - thrown) or 0))
        loc = normalize_location(row.get("location"))
        g["ids"].append(int(row.get("id") or 0))
        g["lots"].append(row)
        g[f"{loc}_rows"].append(row)
        g[f"{loc}_quantity"] += qty
        g[f"{loc}_thrown"] += thrown
        g[f"{loc}_remaining"] += remaining
        g["quantity"] += qty
        g["thrown_away"] += thrown
        g["remaining_quantity"] += remaining
        text = normalize_note(row.get("note"))
        if text and text not in g["_note_parts"]:
            g["_note_parts"].append(text)
    out = []
    for g in groups.values():
        parts = g.pop("_note_parts", [])
        g["notes"] = parts
        g["note"] = " · ".join(parts)
        g["locations"] = [
            loc for loc in LOCATIONS if g.get(f"{loc}_rows")
        ]
        g["lots"].sort(key=lambda r: (
            LOCATIONS.index(normalize_location(r.get("location"))),
            int(r.get("id") or 0)))
        out.append(g)
    return out


def build_entries(store: SpoilageStore, catalog: ReferenceCatalog | None,
                  today: date | None = None,
                  source_db: str | None = None) -> list[dict]:
    """Enriched entries for display (optionally one source database)."""
    today = today or date.today()
    rows = store.list_entries(source_db=source_db)
    return [enrich_entry(r, catalog, today) for r in rows]


def filter_entries(rows: list[dict], query: str) -> list[dict]:
    """Substring filter across upc / title / brand / category / source."""
    q = (query or "").strip().lower()
    if not q:
        return list(rows)
    keys = ("upc", "title", "brand", "category", "source_db", "note")
    return [r for r in rows
            if any(q in str(r.get(k) or "").lower() for k in keys)]


def expiring_entries(store: SpoilageStore, catalog: ReferenceCatalog | None,
                     today: date | None = None,
                     days_ahead: int = REPORT_DAYS) -> list[dict]:
    """Enriched entries expiring today through today + days_ahead."""
    today = today or date.today()
    out = [enrich_entry(r, catalog, today) for r in store.list_entries()]
    out = [e for e in out
           if 0 <= e["days_until"] <= days_ahead
           and int(e.get("remaining_quantity", e.get("quantity", 0))) > 0]
    out.sort(key=lambda e: (e["expiration_date"], e["upc"], e["id"]))
    return out


def red_flag_items(entries: list[dict], today: date | None = None,
                   threshold: int | None = None,
                   flag_days: tuple[int, ...] = RED_FLAG_DAYS) -> list[dict]:
    """Aggregate large quantities expiring in 3-4 days for sale planning.

    Groups entries by UPC across the flag days; returns items whose total
    units in those days is >= threshold (default 12 or env override).
    """
    today = today or date.today()
    threshold = red_flag_threshold(threshold)
    grouped: dict[str, dict] = {}
    for e in entries:
        if e.get("remaining_quantity") is not None:
            qty = int(e.get("remaining_quantity") or 0)
        else:
            qty = max(0, int(e.get("quantity") or 0)
                      - int(e.get("thrown_away") or 0))
        if qty <= 0:
            continue
        days = e.get("days_until")
        if days is None:
            days = days_until(e.get("expiration_date", ""), today)
        if days not in flag_days:
            continue
        upc = str(e.get("upc") or "")
        if not upc:
            continue
        item = grouped.setdefault(upc, {
            "upc": upc,
            "title": e.get("title") or "",
            "brand": e.get("brand") or "",
            "source_db": e.get("source_db") or "",
            "units": 0,
            "dates": set(),
            "days": set(),
        })
        if not item["title"] and e.get("title"):
            item["title"] = e.get("title")
        if not item["brand"] and e.get("brand"):
            item["brand"] = e.get("brand")
        if not item["source_db"] and e.get("source_db"):
            item["source_db"] = e.get("source_db")
        item["units"] += qty
        if e.get("expiration_date"):
            item["dates"].add(e["expiration_date"])
        item["days"].add(days)
    out = []
    for item in grouped.values():
        if item["units"] < threshold:
            continue
        item["dates"] = sorted(item["dates"])
        item["days"] = sorted(item["days"])
        out.append(item)
    out.sort(key=lambda it: (-int(it["units"]),
                             (it["title"] or "").lower(), it["upc"]))
    return out


def red_flag_lines(flags: list[dict]) -> list[str]:
    """Human-readable red-flag notice lines for text reports."""
    lines = []
    for f in flags:
        title = f.get("title") or "(unknown product)"
        extra = [str(x) for x in (f.get("brand"), f.get("source_db")) if x]
        dates = ", ".join(f.get("dates") or [])
        line = (f"🚩 RED FLAG — plan a sale: {title} — {f['units']} units "
                f"expiring in 3–4 days — UPC {f['upc']}")
        if dates:
            line += f" ({dates})"
        if extra:
            line += " · " + " · ".join(extra)
        lines.append(line)
    return lines


def short_date_items(entries: list[dict], today: date | None = None) -> list[dict]:
    """Aggregate active short-dated delivery lots (flagged at check-in)."""
    today = today or date.today()
    grouped: dict[str, dict] = {}
    for e in entries or []:
        if not int(e.get("short_dated") or 0):
            continue
        if normalize_entry_mode(e.get("entry_mode")) == "spoilage":
            continue
        qty = (int(e.get("remaining_quantity") or 0)
               if e.get("remaining_quantity") is not None
               else max(0, int(e.get("quantity") or 0)
                        - int(e.get("thrown_away") or 0)))
        if qty <= 0:
            continue
        upc = str(e.get("upc") or "")
        if not upc:
            continue
        days = e.get("days_until")
        if days is None:
            try:
                days = days_until(e.get("expiration_date", ""), today)
            except ValueError:
                days = 0
        item = grouped.setdefault(upc, {
            "upc": upc,
            "title": e.get("title") or "",
            "brand": e.get("brand") or "",
            "source_db": e.get("source_db") or "",
            "units": 0,
            "dates": set(),
            "days": set(),
        })
        if not item["title"] and e.get("title"):
            item["title"] = e["title"]
        if not item["brand"] and e.get("brand"):
            item["brand"] = e["brand"]
        if not item["source_db"] and e.get("source_db"):
            item["source_db"] = e["source_db"]
        item["units"] += qty
        if e.get("expiration_date"):
            item["dates"].add(e["expiration_date"])
        item["days"].add(int(days))
    out = []
    for item in grouped.values():
        item["dates"] = sorted(item["dates"])
        item["days"] = sorted(item["days"])
        out.append(item)
    out.sort(key=lambda it: (it["dates"][0] if it["dates"] else "9999-99-99",
                             (it["title"] or "").lower(), it["upc"]))
    return out


def short_date_lines(items: list[dict]) -> list[str]:
    """Human-readable short-dated delivery notices for text reports."""
    lines = []
    for f in items:
        title = f.get("title") or "(unknown product)"
        dates = ", ".join(f.get("dates") or [])
        days = sorted(f.get("days") or [])
        when = ""
        if days:
            if days[0] < 0:
                when = f"expired {abs(days[0])} days ago"
            elif days[0] == 0:
                when = "expires today"
            else:
                when = f"expires in {days[0]} day(s)"
        extra = [str(x) for x in (f.get("brand"), f.get("source_db")) if x]
        line = (f"🚩 SHORT-DATED DELIVERY — contact vendor for credit: {title} — "
                f"{f['units']} units")
        if when:
            line += f" ({when})"
        line += f" — UPC {f['upc']}"
        if dates:
            line += f" ({dates})"
        if extra:
            line += " · " + " · ".join(extra)
        lines.append(line)
    return lines


def daily_report_text(entries: list[dict], today: date | None = None,
                      days_ahead: int = REPORT_DAYS,
                      red_flags: list[dict] | None = None,
                      threshold: int | None = None,
                      short_flags: list[dict] | None = None) -> str:
    """Plain-text daily report: 7-day week by default + red-flag notices."""
    today = today or date.today()
    lines = [f"Spoilage report — {today.isoformat()}", ""]
    flags = red_flags if red_flags is not None else red_flag_items(
        entries, today=today, threshold=threshold)
    if flags:
        lines.extend(red_flag_lines(flags))
        lines.append("")
    short_items = (short_flags if short_flags is not None
                   else short_date_items(entries, today=today))
    if short_items:
        lines.extend(short_date_lines(short_items))
        lines.append("")
    for offset in range(0, days_ahead + 1):
        day = (today + timedelta(days=offset)).isoformat()
        if offset == 0:
            heading = f"Today — {day}"
        elif offset == 1:
            heading = f"Tomorrow — {day}"
        else:
            heading = f"In {offset} days — {day}"
        items = sorted((e for e in entries if e["expiration_date"] == day),
                       key=lambda e: ((e.get("title") or "").lower(),
                                      e["upc"], e["id"]))
        plural = "item" if len(items) == 1 else "items"
        lines.append(f"{heading}  ({len(items)} {plural})")
        if not items:
            lines.append("  (none)")
        for e in items:
            bits = [e.get("title") or "(unknown product)"]
            extra = [str(x) for x in (e.get("brand"), e.get("source_db")) if x]
            qty = int(e.get("remaining_quantity", e.get("quantity", 0)))
            line = f"  • {bits[0]} — {qty} units — UPC {e['upc']}"
            if int(e.get("thrown_away") or 0) > 0:
                line += f" ({int(e['thrown_away'])} thrown away)"
            if extra:
                line += " · " + " · ".join(extra)
            lines.append(line)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def csv_safe(value):
    """Neutralize spreadsheet formula prefixes before CSV export."""
    if isinstance(value, str) and value and (
            value[0] in "=+-@\t\r" or value.lstrip()[:1] in "=+-@"):
        return "'" + value
    return value


def export_rows(entries: list[dict]) -> list[dict]:
    """Rows reduced to export fields (CSV column order / JSON objects)."""
    return [{key: e.get(key, "") for key in EXPORT_FIELDS} for e in entries]
