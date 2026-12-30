"""Shared desktop workflow client (Inbox, Tasks, @mentions, users/aisles).

Stdlib-only HTTP client for the Worker /api/workflow/* endpoints. The desktop
apps use a named-user sign-in session (cookies cached in workflow-session.json,
mode 0600) for workflow API calls; the last-known identity remains available as
an offline fallback for local per-aisle / role gating. Passwords are never
saved.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_WORKFLOW_URL = "https://store.example.invalid"
ROLE_LABELS = {"admin": "Admin", "manager": "Manager", "staff": "Staff", "readonly": "Read-only"}
TASK_TYPES = ("counts", "markdowns", "planogram_reset", "receiving", "custom")
TASK_STATUSES = ("open", "in_progress", "blocked", "done")
TASK_PRIORITIES = ("low", "normal", "high", "urgent")
ACCESS_LEVELS = ("none", "read", "write", "manage")

# Canonical per-user permission catalog.  Role defaults mirror the web
# Worker's ``PERMISSION_CATALOG``; individual overrides can flip any toggle.
PERMISSION_CATALOG = (
    {"key": "canRead", "label": "View app data & catalogs", "group": "Basic",
     "description": "Open inventory and spoilage data, search and inspect products.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": True}},
    {"key": "canExport", "label": "Export CSV / JSON", "group": "Basic",
     "description": "Download products, spoilage entries and reports.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": True}},
    {"key": "canCreateProducts", "label": "Create new products", "group": "Inventory",
     "description": "Add products manually, auto-create new scanned products, CoPOS populate/import and audit-product additions.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": False}},
    {"key": "canWriteInventory", "label": "Add / count inventory stock", "group": "Inventory",
     "description": "Scan known products, add stock, adjust counts and edit quantities upward.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": False}},
    {"key": "canAmendInventory", "label": "Amend stock quantities", "group": "Inventory",
     "description": "Use stock amendment / Live Mode inventory-editing tools.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": False}},
    {"key": "canRemoveStock", "label": "Remove stock", "group": "Inventory",
     "description": "Decrease stock quantities (minus qty, bulk decrease, throw away spoilage units).",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": False}},
    {"key": "canResetStock", "label": "Reset / override stock", "group": "Inventory",
     "description": "Zero stock or override counted totals (audit inventory/stock counts, inventory check total reset).",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": False}},
    {"key": "canEditProductMetadata", "label": "Edit product details", "group": "Inventory",
     "description": "Change title, brand, vendor, category, size, SRP/cost and flags; move products between aisles.",
     "roles": {"admin": True, "manager": True, "staff": False, "readonly": False}},
    {"key": "canDeleteInventory", "label": "Delete products", "group": "Inventory",
     "description": "Delete product records from inventory databases (restorable via undo/history).",
     "roles": {"admin": True, "manager": True, "staff": False, "readonly": False}},
    {"key": "canRelookup", "label": "Re-lookup products online", "group": "Inventory",
     "description": "Refresh product metadata from online lookup sources.",
     "roles": {"admin": True, "manager": True, "staff": False, "readonly": False}},
    {"key": "canImportData", "label": "Import / populate data (CoPOS)", "group": "Inventory",
     "description": "Populate or import products, stock and movement data from CoPOS/bridge tools.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": False}},
    {"key": "canManageDatabases", "label": "Manage aisle databases", "group": "Destructive admin",
     "description": "Create, rename, reorder, copy, clear or delete aisle databases.",
     "roles": {"admin": True, "manager": False, "staff": False, "readonly": False}},
    {"key": "canAddCategory", "label": "Manage categories", "group": "Destructive admin",
     "description": "Add, rename or delete categories and apply category changes.",
     "roles": {"admin": True, "manager": False, "staff": False, "readonly": False}},
    {"key": "canSyncWrite", "label": "Sync / cloud data writes", "group": "Destructive admin",
     "description": "Run Sync Data, overwrite catalogs from local/cloud, export sync snapshots.",
     "roles": {"admin": True, "manager": False, "staff": False, "readonly": False}},
    {"key": "canAuditCatalog", "label": "Run catalog audits", "group": "Audits",
     "description": "Audit lost tags / product catalog shelf scans (available to read-only accounts).",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": True}},
    {"key": "canAuditInventory", "label": "Run inventory audit override", "group": "Audits",
     "description": "Run Barcode Inventory stock audits that override counted totals.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": False}},
    {"key": "canAuditStock", "label": "Run spoilage stock audit", "group": "Audits",
     "description": "Audit Spoilage Tracker dated stock lots and correct spoilage stock counts.",
     "roles": {"admin": True, "manager": False, "staff": False, "readonly": False}},
    {"key": "canWriteSpoilage", "label": "Add / edit spoilage entries", "group": "Spoilage",
     "description": "Check in deliveries, inventory checks, back-stocker moves, edit spoilages and notes.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": False}},
    {"key": "canDeleteSpoilage", "label": "Delete / throw away spoilage entries", "group": "Spoilage",
     "description": "Delete entries, restore/purge trash can and discard whole lots.",
     "roles": {"admin": True, "manager": True, "staff": False, "readonly": False}},
    {"key": "canManageRecipients", "label": "Manage report recipients", "group": "Reports & workflow",
     "description": "Edit spoilage report recipients, daily time and frequency settings.",
     "roles": {"admin": True, "manager": False, "staff": False, "readonly": False}},
    {"key": "canSendReportEmail", "label": "Send daily report email", "group": "Reports & workflow",
     "description": "Send or mark the daily spoilage report email manually.",
     "roles": {"admin": True, "manager": False, "staff": False, "readonly": False}},
    {"key": "canManageTasks", "label": "Manage workflow tasks", "group": "Reports & workflow",
     "description": "Create, edit, assign and delete workflow tasks.",
     "roles": {"admin": True, "manager": True, "staff": False, "readonly": False}},
    {"key": "canUseWorkflow", "label": "Use workflow inbox / tasks / notes", "group": "Reports & workflow",
     "description": "Access shared inbox, tasks, notes and @mentions.",
     "roles": {"admin": True, "manager": True, "staff": True, "readonly": True}},
    {"key": "canManagePriceBatches", "label": "Manage price batches", "group": "Reports & workflow",
     "description": "Stage, approve, apply or roll back batch price changes.",
     "roles": {"admin": True, "manager": True, "staff": False, "readonly": False}},
    {"key": "canManageCategoryChanges", "label": "Manage category changes", "group": "Reports & workflow",
     "description": "Stage, approve or apply batch category change records.",
     "roles": {"admin": True, "manager": True, "staff": False, "readonly": False}},
    {"key": "canManageUsers", "label": "Manage users & permissions", "group": "Administration",
     "description": "Create/edit users, assign roles, toggle individual permissions and per-aisle access.",
     "roles": {"admin": True, "manager": False, "staff": False, "readonly": False}},
    {"key": "canManageAisles", "label": "Manage per-aisle access", "group": "Administration",
     "description": "Change which users can see or edit each aisle database.",
     "roles": {"admin": True, "manager": False, "staff": False, "readonly": False}},
)
PERMISSION_KEYS = tuple(item["key"] for item in PERMISSION_CATALOG)
PERMISSION_ROLES = ("admin", "manager", "staff", "readonly")
ROLE_DEFAULTS = {
    role: {item["key"]: bool(item["roles"].get(role, False)) for item in PERMISSION_CATALOG}
    for role in PERMISSION_ROLES
}


def default_permissions(role: str) -> dict:
    """Return the role preset permission map (admin/manager/staff/readonly)."""
    r = role if role in ROLE_DEFAULTS else "readonly"
    return {"role": r, **ROLE_DEFAULTS[r]}


def parse_permission_overrides(raw) -> dict:
    """Accept a JSON string / dict of per-user overrides, keeping known bool keys."""
    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except ValueError:
            return {}
    if not isinstance(data, dict):
        return {}
    return {key: bool(val) for key, val in data.items()
            if key in PERMISSION_KEYS and isinstance(val, bool)}


def permissions_for(role: str, overrides=None) -> dict:
    """Effective permission map: role preset with per-user boolean overrides."""
    base = default_permissions(role)
    for key, val in parse_permission_overrides(overrides).items():
        base[key] = bool(val)
    return base


def permission_catalog_groups() -> list[tuple[str, list[dict]]]:
    """Catalog entries grouped in display order for the User Editor."""
    groups: list[tuple[str, list[dict]]] = []
    for item in PERMISSION_CATALOG:
        if not groups or groups[-1][0] != item["group"]:
            groups.append((item["group"], []))
        groups[-1][1].append(item)
    return groups


class WorkflowError(RuntimeError):
    def __init__(self, message: str, status: int = 0, data: dict | None = None, offline: bool = False):
        super().__init__(message)
        self.status = int(status or 0)
        self.data = data or {}
        self.offline = bool(offline)


def _read_url_file(path: Path) -> str:
    try:
        if not path.is_file():
            return ""
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("url") or "").strip()


def load_workflow_base_url(repo_dir=None) -> str:
    env = os.environ
    for key in ("WORKFLOW_URL", "BARCODE_SYNC_URL", "SPOILAGE_WEB_URL"):
        val = str(env.get(key) or "").strip()
        if val:
            return val.rstrip("/")
    base = Path(repo_dir).resolve() if repo_dir else Path(__file__).resolve().parent
    candidates = []
    for key in ("BARCODE_SYNC_CONFIG", "SPOILAGE_CLOUD_CONFIG"):
        if env.get(key):
            candidates.append(Path(env[key]).expanduser())
    candidates += [
        base / "cloud-sync.json",
        base.parent / "barcode-inventory" / "cloud-sync.json",
        base.parent / "spoilage-tracker" / "cloud-sync.json",
    ]
    for path in candidates:
        url = _read_url_file(path)
        if url:
            return url.rstrip("/")
    return DEFAULT_WORKFLOW_URL


def _cookie_to_dict(c: http.cookiejar.Cookie) -> dict:
    return {
        "version": c.version, "name": c.name, "value": c.value, "domain": c.domain,
        "path": c.path, "secure": bool(c.secure), "expires": c.expires,
        "discard": bool(c.discard),
    }


def _cookie_from_dict(d: dict) -> http.cookiejar.Cookie:
    expires = d.get("expires")
    try:
        expires = int(expires) if expires is not None else None
    except (TypeError, ValueError):
        expires = None
    return http.cookiejar.Cookie(
        version=int(d.get("version") or 0), name=str(d.get("name") or ""),
        value=str(d.get("value") or ""), port=None, port_specified=False,
        domain=str(d.get("domain") or ""), domain_specified=bool(d.get("domain")),
        domain_initial_dot=str(d.get("domain") or "").startswith("."),
        path=str(d.get("path") or "/"), path_specified=True,
        secure=bool(d.get("secure")), expires=expires, discard=bool(d.get("discard")),
        comment=None, comment_url=None, rest={}, rfc2109=False,
    )


def access_for_slug(identity, slug: str) -> str:
    """Mirror Worker aisleAccessFor: none/read/write/manage."""
    if not identity:
        return "manage"
    user = identity.get("user") if isinstance(identity.get("user"), dict) else identity
    if not isinstance(user, dict):
        return "manage"
    role = str(user.get("role") or "readonly")
    if role == "admin" or user.get("via_token"):
        return "manage"
    if not identity.get("aisles_restricted"):
        return "manage" if role == "manager" else ("write" if role == "staff" else "read")
    found = None
    for a in identity.get("aisles") or []:
        if str(a.get("slug") or "") == str(slug or ""):
            found = a
            break
    raw = str(found.get("access") if found else "none") or "none"
    if raw not in ("read", "write", "manage"):
        raw = "none"
    if role == "readonly":
        return "none" if raw == "none" else "read"
    if role == "staff":
        return "read" if raw == "read" else ("none" if raw == "none" else "write")
    return raw if role == "manager" else "none"


def access_for_label(identity, label: str) -> str:
    """Map a local display label / local slug to the remote aisle assignment."""
    if not identity:
        return "manage"
    user = identity.get("user") if isinstance(identity.get("user"), dict) else identity
    if not isinstance(user, dict):
        return "manage"
    role = str(user.get("role") or "readonly")
    if role == "admin" or user.get("via_token") or not identity.get("aisles_restricted"):
        return access_for_slug(identity, "") if role in ("admin", "manager") else (
            "write" if role == "staff" else "read")
    lbl = str(label or "").strip()
    slug = re.sub(r"[^a-z0-9]+", "-", lbl.lower()).strip("-") or lbl.lower()
    for a in identity.get("aisles") or []:
        if str(a.get("slug") or "") == slug or str(a.get("label") or "").lower() == lbl.lower():
            return access_for_slug(identity, a.get("slug") or slug)
    return "none"


def username_from_identity(identity) -> str:
    if not identity:
        return ""
    user = identity.get("user") if isinstance(identity.get("user"), dict) else identity
    return str(user.get("username") or "") if isinstance(user, dict) else ""


def display_name_from_identity(identity) -> str:
    if not identity:
        return ""
    user = identity.get("user") if isinstance(identity.get("user"), dict) else identity
    if isinstance(user, dict):
        return str(user.get("display_name") or user.get("username") or "")
    return ""


class WorkflowClient:
    def __init__(self, base_url: str | None = None, state_path: str | Path | None = None, timeout: float = 15.0, repo_dir=None):
        self.repo_dir = Path(repo_dir).resolve() if repo_dir else Path(__file__).resolve().parent
        self.base_url = (base_url or load_workflow_base_url(self.repo_dir)).rstrip("/")
        if state_path is not None:
            self.state_path = Path(state_path)
        elif os.environ.get("WORKFLOW_SESSION_PATH"):
            self.state_path = Path(os.environ["WORKFLOW_SESSION_PATH"]).expanduser()
        else:
            self.state_path = self.repo_dir / "workflow-session.json"
        self.timeout = timeout
        self.cookies = http.cookiejar.CookieJar()
        self.identity: dict | None = None
        self.signed_in = False
        self.offline = False
        self.last_error = ""

    # -- persistence ---------------------------------------------------------
    def _save_state(self) -> None:
        try:
            data = {
                "base_url": self.base_url,
                "cookies": [_cookie_to_dict(c) for c in self.cookies],
                "identity": self.identity,
            }
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            try:
                os.chmod(self.state_path, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    def _clear_state(self) -> None:
        self.identity = None
        self.signed_in = False
        try:
            if self.state_path.exists():
                self.state_path.unlink()
        except OSError:
            pass

    def _load_state(self) -> None:
        try:
            if not self.state_path.is_file():
                return
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if not self.base_url and data.get("base_url"):
            self.base_url = str(data["base_url"]).rstrip("/")
        jar = http.cookiejar.CookieJar()
        for c in data.get("cookies") or []:
            try:
                jar.set_cookie(_cookie_from_dict(c))
            except Exception:
                continue
        self.cookies = jar
        ident = data.get("identity")
        if isinstance(ident, dict):
            self.identity = ident

    def restore(self) -> dict | None:
        """Load cached session/identity, then try an online session refresh."""
        self._load_state()
        if not self.identity:
            return None
        try:
            ok = self.refresh_session()
            if ok:
                return self.identity
        except WorkflowError as exc:
            if exc.offline:
                self.offline = True
                self.signed_in = False
                self.last_error = "Offline — using last-known identity and aisle permissions."
                return self.identity
            self.last_error = str(exc)
        self.signed_in = False
        return self.identity

    # -- HTTP ---------------------------------------------------------------
    def _request(self, path: str, method: str = "GET", body=None):
        if not self.base_url:
            raise WorkflowError("Workflow URL is not configured.", 0, offline=True)
        url = self.base_url + path
        headers = {
            "Accept": "application/json",
            "User-Agent": "store-workflow-desktop/1.0",
            "Origin": self.base_url,
            "Referer": self.base_url + "/",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                self.offline = False
                try:
                    return json.loads(raw)
                except ValueError:
                    return {"raw": raw}
        except urllib.error.HTTPError as exc:
            raw = ""
            try:
                raw = exc.read().decode("utf-8", "replace")
            except Exception:
                pass
            try:
                payload = json.loads(raw) if raw else {}
            except ValueError:
                payload = {}
            message = payload.get("message") or payload.get("error") or f"Request failed ({exc.code})"
            if exc.code in (401, 403) and path not in ("/api/login",):
                self.signed_in = False
            raise WorkflowError(str(message), exc.code, payload) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self.offline = True
            self.last_error = "Offline — using last-known identity and aisle permissions."
            raise WorkflowError("Could not reach the workflow server.", 0, offline=True) from exc

    def _identity_from_session(self, data: dict) -> dict:
        user: dict = data.get("user") if isinstance(data.get("user"), dict) else {}
        if not user and isinstance(data.get("ok"), bool) and isinstance(data.get("username"), str):
            user = {"username": data.get("username"), "display_name": data.get("display_name"),
                    "role": data.get("role"), "via_token": bool(data.get("via_token"))}
        return {
            "user": user,
            "permissions": data.get("permissions") or {},
            "aisles_restricted": bool(data.get("aisles_restricted") or user.get("aisles_restricted")),
            "aisles": data.get("aisles") or [],
            "must_change_password": bool(data.get("must_change_password") or user.get("must_change_password")),
        }

    def refresh_session(self) -> bool:
        try:
            data = self._request("/api/session")
        except WorkflowError:
            raise
        if not data.get("authenticated"):
            self.signed_in = False
            return False
        ident = self._identity_from_session(data)
        if ident.get("must_change_password"):
            self.last_error = "A password change is required on the web app before workflow features can be used."
            self.identity = ident
            self.signed_in = False
            self._save_state()
            return False
        self.identity = ident
        self.signed_in = True
        self.offline = False
        self.last_error = ""
        self._save_state()
        return True

    def login(self, username: str, password: str) -> dict:
        data = self._request("/api/login", "POST", {"username": username, "password": password})
        if data.get("must_change_password") or (data.get("user") or {}).get("must_change_password"):
            raise WorkflowError("Set a new password on the web app before using workflow features.", 403, data)
        ident = self._identity_from_session(data)
        self.identity = ident
        self.signed_in = True
        self.offline = False
        self.last_error = ""
        self._save_state()
        return ident

    def logout(self) -> None:
        try:
            self._request("/api/logout", "POST", {})
        except WorkflowError:
            pass
        self.cookies = http.cookiejar.CookieJar()
        self._clear_state()

    # -- workflow API -------------------------------------------------------
    def directory(self):
        return self._request("/api/workflow/directory").get("users") or []

    def inbox(self, limit: int = 100, unread_only: bool = False):
        q = f"?limit={int(limit)}" + ("&unread_only=1" if unread_only else "")
        return self._request("/api/workflow/inbox" + q)

    def mark_read(self, ids) -> dict:
        return self._request("/api/workflow/inbox/read", "POST", {"ids": list(ids)})

    def mark_all_read(self) -> dict:
        return self._request("/api/workflow/inbox/read", "POST", {"all": True})

    def activity(self, limit: int = 100):
        return self._request(f"/api/activity?limit={int(limit)}").get("entries") or []

    def access_log(self, limit: int = 300, kind: str = "all", query: str = ""):
        params = {"limit": str(int(limit))}
        if kind and kind != "all":
            params["kind"] = str(kind)
        if query:
            params["q"] = str(query)
        return self._request("/api/admin/access-log?" + urllib.parse.urlencode(params))

    def copos_lookup(self, upcs=None, db: str = "", items=None):
        """Read-only per-UPC CoPOS lookup for the inventory populate dialog."""
        body = {}
        if items is not None:
            body["items"] = [dict(it) if isinstance(it, dict) else {"upc": str(it)} for it in items]
        else:
            if isinstance(upcs, str):
                values = [v.strip() for v in re.split(r"[\s,;]+", upcs) if v.strip()]
            else:
                values = [str(v).strip() for v in (upcs or []) if str(v).strip()]
            body["upcs"] = values
        if db:
            body["db"] = str(db).strip()
        return self._request("/api/copos/bridge/lookup", "POST", body)

    def list_tasks(self, status: str = "active", task_type: str = "", db_slug: str = "", assignee: str = "", include_done: bool = False):
        params = {"limit": "300"}
        if include_done or status == "all":
            params["include_done"] = "1"
        elif status and status != "active":
            params["status"] = status
        if task_type:
            params["task_type"] = task_type
        if db_slug:
            params["db_slug"] = db_slug
        if assignee:
            params["assignee"] = assignee
        return self._request("/api/workflow/tasks?" + urllib.parse.urlencode(params))

    def get_task(self, task_id: int):
        return self._request(f"/api/workflow/tasks/{int(task_id)}").get("task")

    def create_task(self, payload: dict):
        return self._request("/api/workflow/tasks", "POST", payload).get("task")

    def update_task(self, task_id: int, payload: dict):
        return self._request(f"/api/workflow/tasks/{int(task_id)}", "PATCH", payload).get("task")

    def claim_task(self, task_id: int):
        return self._request(f"/api/workflow/tasks/{int(task_id)}", "PATCH", {"action": "claim"}).get("task")

    def unclaim_task(self, task_id: int):
        return self._request(f"/api/workflow/tasks/{int(task_id)}", "PATCH", {"action": "unclaim"}).get("task")

    def delete_task(self, task_id: int):
        return self._request(f"/api/workflow/tasks/{int(task_id)}", "DELETE")

    def task_notes(self, task_id: int):
        return self._request(f"/api/workflow/notes?task_id={int(task_id)}&limit=100").get("notes") or []

    def add_note(self, body: str, task_id: int = 0, db_slug: str = "", upc: str = ""):
        payload = {"body": body}
        if task_id:
            payload["task_id"] = int(task_id)
        else:
            payload["db_slug"] = db_slug
            if upc:
                payload["upc"] = upc
        return self._request("/api/workflow/notes", "POST", payload)

    def delete_note(self, note_id: int):
        return self._request(f"/api/workflow/notes/{int(note_id)}", "DELETE")

    def list_users(self):
        return self._request("/api/workflow/users")

    def update_user(self, user_id: int, payload: dict):
        return self._request(f"/api/workflow/users/{int(user_id)}", "PATCH", payload).get("user")

    def create_user(self, payload: dict):
        return self._request("/api/workflow/users", "POST", payload).get("user")

    # -- price batches -----------------------------------------------------
    def list_price_batches(self, status: str = ""):
        params = {}
        if status and status != "all":
            params["status"] = status
        path = "/api/price-batches" + (("?" + urllib.parse.urlencode(params)) if params else "")
        return self._request(path)

    def get_price_batch(self, batch_id: int):
        return self._request(f"/api/price-batches/{int(batch_id)}")

    def create_price_batch(self, payload: dict):
        return self._request("/api/price-batches", "POST", payload).get("batch")

    def update_price_batch(self, batch_id: int, payload: dict):
        return self._request(f"/api/price-batches/{int(batch_id)}", "PATCH", payload).get("batch")

    def price_batch_action(self, batch_id: int, action: str):
        return self._request(f"/api/price-batches/{int(batch_id)}/{action}", "POST", {})

    # -- category parity / approval ---------------------------------------
    def category_audit(self):
        return self._request("/api/category-changes/audit")

    def list_category_changes(self):
        return self._request("/api/category-changes")

    def preview_category_change(self, old_name: str, new_name: str):
        return self._request("/api/category-changes/preview", "POST", {
            "old_name": old_name, "new_name": new_name,
        }).get("preview") or {}

    def create_category_change(self, old_name: str, new_name: str, note: str = ""):
        return self._request("/api/category-changes", "POST", {
            "old_name": old_name, "new_name": new_name, "note": note,
        }).get("request")

    def category_change_action(self, request_id: int, action: str):
        return self._request(f"/api/category-changes/{int(request_id)}/{action}", "POST", {})
