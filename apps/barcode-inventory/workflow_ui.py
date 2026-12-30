"""Desktop workflow Tk window: sign-in, Inbox, Tasks + notes/@mentions,
Activity, and admin Users/per-aisle permissions.

The same module is shared by barcode-inventory and spoilage-tracker desktop
apps; it talks to the common Worker /api/workflow/* endpoints through
WorkflowClient. API permissions are authoritative; the UI mirrors them.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from workflow_client import (
    ACCESS_LEVELS, ROLE_LABELS, TASK_PRIORITIES, TASK_STATUSES, TASK_TYPES,
    WorkflowClient, WorkflowError, access_for_slug, display_name_from_identity,
    username_from_identity, PERMISSION_CATALOG, default_permissions, permission_catalog_groups,
)

TYPE_LABELS = {
    "counts": "Counts", "markdowns": "Markdowns", "planogram_reset": "Aisle reset",
    "receiving": "Receiving", "custom": "Custom",
}
STATUS_LABELS = {"open": "Open", "in_progress": "In progress", "blocked": "Blocked", "done": "Finished"}
PRIORITY_LABELS = {"low": "Low", "normal": "Normal", "high": "High", "urgent": "Urgent"}
KIND_LABELS = {
    "task_assigned": "Assignment", "task_updated": "Task update", "task_comment": "Task note",
    "mention": "Mention", "conflict": "Conflict", "activity": "Activity",
}


def _make_tree(parent, columns, headings, widths=None, height=8, selectmode="browse"):
    frame = tk.Frame(parent)
    tree = ttk.Treeview(frame, columns=columns, show="headings", height=height, selectmode=selectmode)
    for i, col in enumerate(columns):
        tree.heading(col, text=headings[i])
        tree.column(col, width=(widths[i] if widths else 110), anchor="w", stretch=True)
    yscroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=yscroll.set)
    tree.pack(side="left", fill="both", expand=True)
    yscroll.pack(side="right", fill="y")
    return frame, tree


class LoginMixin:
    """Sign-in controls shared by the main window and the user switch flow."""

    def _build_login_panel(self, parent):
        panel = tk.Frame(parent, padx=18, pady=14)
        tk.Label(panel, text="Sign in with your store workflow account", font=("TkDefaultFont", 13, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        tk.Label(panel, text="Username:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        self.login_user_var = tk.StringVar()
        user_entry = ttk.Entry(panel, textvariable=self.login_user_var, width=28)
        user_entry.grid(row=1, column=1, sticky="w", pady=4)
        tk.Label(panel, text="Password:").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=4)
        self.login_pass_var = tk.StringVar()
        pass_entry = ttk.Entry(panel, textvariable=self.login_pass_var, show="•", width=28)
        pass_entry.grid(row=2, column=1, sticky="w", pady=4)
        self.login_error_var = tk.StringVar(value="")
        tk.Label(panel, textvariable=self.login_error_var, fg="#b3261e", anchor="w", justify="left", wraplength=420).grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 6))
        tk.Label(panel, text="Your sign-in session is cached locally (never your password) for workflow actions; if offline, the last-known role and aisle permissions still guard local editing.", fg="#666666", wraplength=480, justify="left").grid(row=4, column=0, columnspan=2, sticky="w", pady=(0, 8))

        def submit():
            username = self.login_user_var.get().strip()
            password = self.login_pass_var.get()
            if not username or not password:
                self.login_error_var.set("Enter your username and password.")
                return
            try:
                identity = self.client.login(username, password)
                self.login_pass_var.set("")
                self.login_error_var.set("")
                self._after_identity_change(refresh=True)
            except WorkflowError as exc:
                self.login_error_var.set(str(exc))

        btn = ttk.Button(panel, text="Sign in", command=submit)
        btn.grid(row=5, column=1, sticky="w")
        pass_entry.bind("<Return>", lambda _e: submit())
        user_entry.bind("<Return>", lambda _e: pass_entry.focus_set())
        return panel


class TaskEditor(tk.Toplevel):
    def __init__(self, parent, client, directory, aisles, task=None, on_done=None):
        super().__init__(parent)
        self.client = client
        self.directory = directory or []
        self.aisles = aisles or []
        self.task = task or {}
        self.on_done = on_done
        self.editing = bool(task)
        self.title("Edit task" if self.editing else "New task")
        self.resizable(False, False)
        self.transient(parent)
        form = tk.Frame(self, padx=14, pady=12)
        form.pack(fill="both", expand=True)
        self.vars = {}
        fields = [
            ("title", "Title:", "entry"),
            ("task_type", "Type:", [TYPE_LABELS[t] for t in TASK_TYPES]),
            ("status", "Status:", [STATUS_LABELS[s] for s in TASK_STATUSES]),
            ("priority", "Priority:", [PRIORITY_LABELS[p] for p in TASK_PRIORITIES]),
            ("assignee_user_id", "Assignee:", ["Unassigned"] + [f"{u.get('display_name') or u.get('username')} (@{u.get('username')})" for u in self.directory]),
            ("db_slug", "Aisle:", ["Store-wide / no aisle"] + [f"{a.get('label') or a.get('slug')} [{a.get('slug')}] ({a.get('access')})" for a in self.aisles]),
            ("due_date", "Due date (YYYY-MM-DD):", "entry"),
            ("upc", "UPC / product (optional):", "entry"),
            ("description", "Description:", "text"),
        ]
        self.label_to_key = {}
        row = 0
        for key, label, kind in fields:
            tk.Label(form, text=label).grid(row=row, column=0, sticky="nw", padx=(0, 8), pady=4)
            if key == "assignee_user_id":
                widget = ttk.Combobox(form, values=kind, width=46, state="readonly")
                cur_name = self.task.get("assignee_username") or ""
                cur_text = "Unassigned"
                for u in self.directory:
                    if u.get("username") == cur_name:
                        cur_text = f"{u.get('display_name') or u.get('username')} (@{u.get('username')})"
                        break
                widget.set(cur_text)
                self.label_to_key[id(widget)] = kind
            elif key == "db_slug":
                widget = ttk.Combobox(form, values=kind, width=46, state="readonly")
                cur = self.task.get("db_slug") or ""
                cur_text = "Store-wide / no aisle"
                for a in self.aisles:
                    if a.get("slug") == cur:
                        cur_text = f"{a.get('label') or a.get('slug')} [{a.get('slug')}] ({a.get('access')})"
                        break
                widget.set(cur_text)
                self.label_to_key[id(widget)] = kind
            elif key == "task_type":
                widget = ttk.Combobox(form, values=kind, width=46, state="readonly")
                widget.set(TYPE_LABELS.get(self.task.get("task_type") or "custom", "Custom"))
                self.label_to_key[id(widget)] = TASK_TYPES
            elif key == "status":
                widget = ttk.Combobox(form, values=kind, width=46, state="readonly")
                widget.set(STATUS_LABELS.get(self.task.get("status") or "open", "Open"))
                self.label_to_key[id(widget)] = TASK_STATUSES
            elif key == "priority":
                widget = ttk.Combobox(form, values=kind, width=46, state="readonly")
                widget.set(PRIORITY_LABELS.get(self.task.get("priority") or "normal", "Normal"))
                self.label_to_key[id(widget)] = TASK_PRIORITIES
            elif kind == "text":
                widget = tk.Text(form, width=48, height=5, wrap="word")
                widget.insert("1.0", self.task.get("description") or "")
            else:
                widget = ttk.Entry(form, width=48)
                widget.insert(0, str(self.task.get(key) or ""))
            widget.grid(row=row, column=1, sticky="ew", pady=4)
            self.vars[key] = widget
            row += 1
        self.error_var = tk.StringVar(value="")
        tk.Label(form, textvariable=self.error_var, fg="#b3261e", wraplength=460, justify="left").grid(row=row, column=0, columnspan=2, sticky="w", pady=(4, 4))
        row += 1
        btns = tk.Frame(form)
        btns.grid(row=row, column=0, columnspan=2, sticky="e")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Save task" if self.editing else "Create task", command=self.save).pack(side="right")

    def save(self):
        def val(key):
            w = self.vars[key]
            return w.get("1.0", "end").strip() if isinstance(w, tk.Text) else w.get().strip()

        title = val("title")
        if not title:
            self.error_var.set("Task title is required.")
            return
        def combo_value(key, mapping, labels=None):
            text = self.vars[key].get().strip()
            if labels:
                return labels.get(text, text)
            return mapping.get(text, mapping.get("", text))

        # Reverse label maps
        type_label_to_key = {v: k for k, v in TYPE_LABELS.items()}
        status_label_to_key = {v: k for k, v in STATUS_LABELS.items()}
        priority_label_to_key = {v: k for k, v in PRIORITY_LABELS.items()}
        task_type = type_label_to_key.get(val("task_type"), val("task_type") or "custom")
        status = status_label_to_key.get(val("status"), val("status") or "open")
        priority = priority_label_to_key.get(val("priority"), val("priority") or "normal")
        assignee_text = val("assignee_user_id")
        assignee_id = 0
        for u in self.directory:
            label = f"{u.get('display_name') or u.get('username')} (@{u.get('username')})"
            if label == assignee_text:
                assignee_id = int(u.get("id") or 0)
                break
        aisle_text = val("db_slug")
        db_slug = ""
        for a in self.aisles:
            label = f"{a.get('label') or a.get('slug')} [{a.get('slug')}] ({a.get('access')})"
            if label == aisle_text:
                db_slug = str(a.get("slug") or "")
                break
        payload = {
            "title": title, "task_type": task_type, "status": status, "priority": priority,
            "assignee_user_id": assignee_id, "assignee_username": "", "db_slug": db_slug,
            "due_date": val("due_date"), "upc": val("upc"), "description": val("description"),
        }
        try:
            if self.editing:
                payload["base_rev"] = int(self.task.get("rev") or 0)
                task = self.client.update_task(int(self.task["id"]), payload)
            else:
                task = self.client.create_task(payload)
        except WorkflowError as exc:
            self.error_var.set(str(exc))
            return
        if self.on_done:
            self.on_done(task)
        self.destroy()


class UserEditor(tk.Toplevel):
    def __init__(self, parent, client, databases, user=None, on_done=None):
        super().__init__(parent)
        self.client = client
        self.databases = databases or []
        self.user = user or {}
        self.on_done = on_done
        self.editing = bool(user)
        self.title(f"Edit {self.user.get('username')}" if self.editing else "Create user")
        self.geometry("720x780")
        self.transient(parent)
        outer = tk.Frame(self, padx=14, pady=12)
        outer.pack(fill="both", expand=True)
        top = tk.Frame(outer)
        top.pack(fill="x")
        self.vars = {}
        rows = [("username", "Username"), ("display_name", "Display name"), ("role", "Role"), ("email", "Email"), ("password", "Password" + (" (blank = keep)" if self.editing else ""))]
        for i, (key, label) in enumerate(rows):
            tk.Label(top, text=label + ":").grid(row=i, column=0, sticky="e", padx=(0, 8), pady=2)
            if key == "role":
                w = ttk.Combobox(top, values=["staff", "manager", "admin", "readonly"], state="readonly", width=30)
                w.set(self.user.get("role") or "staff")
            else:
                w = ttk.Entry(top, width=34, show="•" if key == "password" else "")
                val = self.user.get(key) or ""
                if key == "username" and self.editing:
                    w.insert(0, val)
                    w.configure(state="disabled")
                elif val:
                    w.insert(0, str(val))
            w.grid(row=i, column=1, sticky="w", pady=2)
            self.vars[key] = w
        self.notify_var = tk.BooleanVar(value=self.user.get("notify_email", True) is not False)
        self.restricted_var = tk.BooleanVar(value=bool(self.user.get("aisles_restricted")))
        self.active_var = tk.BooleanVar(value=self.user.get("active", True) is not False)
        self.must_change_var = tk.BooleanVar(value=bool(self.user.get("must_change_password")) if self.editing else True)
        checks = tk.Frame(outer)
        checks.pack(fill="x", pady=(8, 4))
        ttk.Checkbutton(checks, text="Email notifications (assignments, mentions, updates, conflicts)", variable=self.notify_var).pack(anchor="w")
        ttk.Checkbutton(checks, text="Restrict this user to selected aisles (unchecked = role defaults / all aisles)", variable=self.restricted_var).pack(anchor="w")
        if self.editing:
            ttk.Checkbutton(checks, text="Active account", variable=self.active_var).pack(anchor="w")
        ttk.Checkbutton(checks, text="Require password change at next login", variable=self.must_change_var).pack(anchor="w")
        tk.Label(outer, text="Individual permissions — toggles override the role defaults for this user (role presets: Admin all, Staff operational stock/entry tools, Read-only view/export).",
                 wraplength=680, justify="left", fg="#555555").pack(anchor="w", pady=(6, 2))
        perm_wrap = tk.Frame(outer)
        perm_wrap.pack(fill="x", pady=(0, 6))
        self.permission_vars = {}
        effective = dict(self.user.get("permissions") or {})
        role_defaults = default_permissions(str(self.user.get("role") or "staff"))
        pr = 0
        for group, items in permission_catalog_groups():
            tk.Label(perm_wrap, text=group, font=("TkDefaultFont", 9, "bold")).grid(
                row=pr, column=0, columnspan=2, sticky="w", pady=(4, 0))
            pr += 1
            for idx, item in enumerate(items):
                key = str(item["key"])
                var = tk.BooleanVar(value=bool(effective.get(key, role_defaults.get(key, False))))
                cb = ttk.Checkbutton(perm_wrap, text=str(item["label"]), variable=var)
                cb.grid(row=pr + (idx // 2), column=idx % 2, sticky="w", padx=(0, 12))
                self.permission_vars[key] = var
            pr += (len(items) + 1) // 2
        self.role_widget = self.vars["role"]
        self.role_widget.bind("<<ComboboxSelected>>", self._on_role_changed)
        ttk.Button(outer, text="Reset permissions to role defaults",
                   command=self._reset_permissions_to_role_defaults).pack(anchor="w")
        tk.Label(outer, text="Per-aisle access: None hides the aisle, Read allows viewing, Write allows stock edits, Manage adds task management. Admins always have all aisles; read-only caps at Read; staff caps at Write.", wraplength=600, justify="left", fg="#555555").pack(anchor="w", pady=(4, 6))
        self.assign_frame, self.assign_tree = _make_tree(
            outer, ("label", "slug", "access"), ("Aisle database", "Slug", "Access"), (220, 140, 110), height=10
        )
        self.assign_frame.pack(fill="both", expand=True)
        assign = {str(a.get("db_slug")): str(a.get("access") or "read") for a in self.user.get("aisles") or []}
        self._assign_map = {str(d.get("slug")): assign.get(str(d.get("slug")), "none") for d in self.databases}
        for d in self.databases:
            slug = str(d.get("slug") or "")
            self.assign_tree.insert("", "end", iid=slug, values=(d.get("label") or slug, slug, self._assign_map.get(slug, "none")))
        edit_row = tk.Frame(outer)
        edit_row.pack(fill="x", pady=(6, 0))
        tk.Label(edit_row, text="Selected aisle access:").pack(side="left")
        self.access_var = tk.StringVar(value="none")
        self.access_combo = ttk.Combobox(edit_row, textvariable=self.access_var, values=list(ACCESS_LEVELS), state="readonly", width=12)
        self.access_combo.pack(side="left", padx=6)
        ttk.Button(edit_row, text="Apply to selected aisle", command=self._apply_access).pack(side="left")
        self.assign_tree.bind("<<TreeviewSelect>>", self._on_assign_select)
        self.error_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.error_var, fg="#b3261e", wraplength=600, justify="left").pack(anchor="w", pady=(6, 2))
        btns = tk.Frame(outer)
        btns.pack(fill="x")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Save user" if self.editing else "Create user", command=self.save).pack(side="right")

    def permission_value(self, key: str) -> bool:
        var = self.permission_vars.get(str(key))
        return bool(var is not None and var.get())

    def set_permission(self, key: str, checked: bool) -> None:
        var = self.permission_vars.get(str(key))
        if var is not None:
            var.set(bool(checked))

    def _permission_payload(self) -> dict:
        return {key: bool(var.get()) for key, var in self.permission_vars.items()}

    def _reset_permissions_to_role_defaults(self, role: str | None = None):
        defaults = default_permissions(str(role or self.vars["role"].get() or "staff"))
        for key, var in self.permission_vars.items():
            var.set(bool(defaults.get(key, False)))

    def _on_role_changed(self, _event=None):
        self._reset_permissions_to_role_defaults()

    def _on_assign_select(self, _event=None):
        sel = self.assign_tree.selection()
        if sel:
            self.access_var.set(self._assign_map.get(sel[0], "none"))

    def _apply_access(self):
        sel = self.assign_tree.selection()
        if not sel:
            return
        slug = sel[0]
        val = self.access_var.get()
        if val not in ACCESS_LEVELS:
            val = "none"
        self._assign_map[slug] = val
        vals = list(self.assign_tree.item(slug, "values"))
        vals[2] = val
        self.assign_tree.item(slug, values=vals)

    def save(self):
        def val(key):
            return self.vars[key].get().strip()
        username = (self.user.get("username") if self.editing else val("username")).strip().lower()
        role = val("role") or "staff"
        aisles = [{"db_slug": slug, "access": acc} for slug, acc in self._assign_map.items() if acc and acc != "none"]
        payload = {
            "display_name": val("display_name"), "role": role, "email": val("email"),
            "notify_email": bool(self.notify_var.get()), "aisles_restricted": bool(self.restricted_var.get()),
            "must_change_password": bool(self.must_change_var.get()), "aisles": aisles,
            "permissions": self._permission_payload(),
        }
        if self.editing:
            payload["active"] = bool(self.active_var.get())
        try:
            if self.editing:
                user = self.client.update_user(int(self.user["id"]), payload)
            else:
                password = val("password")
                if not username or not password:
                    self.error_var.set("Username and password are required for a new user.")
                    return
                payload["username"] = username
                payload["password"] = password
                user = self.client.create_user(payload)
        except WorkflowError as exc:
            self.error_var.set(str(exc))
            return
        if self.on_done:
            self.on_done(user)
        self.destroy()


class WorkflowWindow(tk.Toplevel, LoginMixin):
    """Non-modal workflow window attached to a desktop app."""

    def __init__(self, parent, client: WorkflowClient | None = None, on_identity=None, app_name: str = "Store"):
        super().__init__(parent)
        self.client = client or WorkflowClient()
        self.on_identity = on_identity
        # Cached session cookies are loaded at app start, but signed_in only
        # becomes true after an online /api/session refresh.  Refresh here so
        # an already-logged-in desktop user doesn't see the "sign in required"
        # offline banner.
        if not getattr(self.client, "signed_in", False):
            restore = getattr(self.client, "restore", None)
            if callable(restore):
                try:
                    restore()
                except Exception as exc:
                    if not getattr(self.client, "last_error", ""):
                        try:
                            self.client.last_error = str(exc)
                        except Exception:
                            pass
        self.title(f"{app_name} — Workflow, tasks & inbox")
        self.geometry("1080x760")
        self.minsize(900, 620)
        self.directory = []
        self.tasks = []
        self.inbox_data = None
        self.current_task = None
        self.task_notes = []
        self.users_data = None
        self.users_by_id = {}
        self.inbox_task_by_iid = {}
        self._build_ui()
        self._after_identity_change(refresh=True)

    # -- UI construction -----------------------------------------------------
    def _build_ui(self):
        top = tk.Frame(self, padx=14, pady=8)
        top.pack(fill="x")
        self.user_var = tk.StringVar(value="Not signed in")
        tk.Label(top, textvariable=self.user_var, font=("TkDefaultFont", 12, "bold")).pack(side="left")
        self.status_var = tk.StringVar(value="")
        tk.Label(top, textvariable=self.status_var, fg="#666666").pack(side="left", padx=(12, 0))
        ttk.Button(top, text="Close", command=self.destroy).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.refresh_all).pack(side="right", padx=(0, 6))
        self.btn_price_batches = ttk.Button(top, text="Price batches…", command=self._open_price_batches, state="disabled")
        self.btn_price_batches.pack(side="right", padx=(0, 6))
        self.btn_categories = ttk.Button(top, text="Categories…", command=self._open_category_changes, state="disabled")
        self.btn_categories.pack(side="right", padx=(0, 6))
        ttk.Button(top, text="Log out", command=self._logout).pack(side="right", padx=(0, 6))
        ttk.Button(top, text="Switch user / Sign in", command=self._show_login).pack(side="right", padx=(0, 6))

        self.content = tk.Frame(self)
        self.content.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.login_container = tk.Frame(self.content)
        self.login_panel = self._build_login_panel(self.login_container)
        self.login_panel.pack(anchor="w")
        self.main_container = tk.Frame(self.content)

        self.notebook = ttk.Notebook(self.main_container)
        self.notebook.pack(fill="both", expand=True)
        self._build_inbox_tab()
        self._build_tasks_tab()
        self._build_activity_tab()
        self._build_users_tab()
        self._build_access_tab()

    def _build_inbox_tab(self):
        tab = tk.Frame(self.notebook, padx=8, pady=8)
        self.notebook.add(tab, text="Inbox")
        bar = tk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="Refresh inbox", command=self.load_inbox).pack(side="left")
        ttk.Button(bar, text="Mark read", command=self._mark_selected_read).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Mark all read", command=self._mark_all_read).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Open task", command=self._open_inbox_task).pack(side="left", padx=(6, 0))
        self.inbox_show_read_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Show read", variable=self.inbox_show_read_var, command=self.load_inbox).pack(side="left", padx=(6, 0))
        self.unread_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.unread_var, fg="#666666").pack(side="left", padx=(12, 0))
        frame, self.inbox_tree = _make_tree(
            tab, ("kind", "time", "title", "actor"), ("Kind", "Time", "Title", "Actor"),
            (100, 130, 420, 140), height=9,
        )
        frame.pack(fill="both", expand=True)
        self.inbox_tree.bind("<<TreeviewSelect>>", lambda _e: self._show_inbox_detail())
        self.inbox_detail = tk.Text(tab, height=9, wrap="word", state="disabled")
        self.inbox_detail.pack(fill="x", pady=(8, 0))

    def _build_tasks_tab(self):
        tab = tk.Frame(self.notebook, padx=8, pady=8)
        self.notebook.add(tab, text="Tasks")
        bar = tk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        tk.Label(bar, text="Status:").pack(side="left")
        self.task_status_var = tk.StringVar(value="Active tasks (not finished)")
        self.task_status_combo = ttk.Combobox(bar, textvariable=self.task_status_var, state="readonly", width=24,
                                              values=["Active tasks (not finished)", "Open", "In progress", "Blocked", "Finished tasks", "All tasks"])
        self.task_status_combo.pack(side="left", padx=(4, 8))
        tk.Label(bar, text="Type:").pack(side="left")
        self.task_type_var = tk.StringVar(value="All types")
        self.task_type_combo = ttk.Combobox(bar, textvariable=self.task_type_var, state="readonly", width=16,
                                            values=["All types"] + [TYPE_LABELS[t] for t in TASK_TYPES])
        self.task_type_combo.pack(side="left", padx=(4, 8))
        ttk.Button(bar, text="Refresh", command=self.load_tasks).pack(side="left")
        self.btn_finished_tasks = ttk.Button(bar, text="Finished tasks", command=self._toggle_finished_tasks)
        self.btn_finished_tasks.pack(side="left", padx=(6, 0))
        self.btn_new_task = ttk.Button(bar, text="New task…", command=self._new_task)
        self.btn_new_task.pack(side="left", padx=(6, 0))
        self.btn_edit_task = ttk.Button(bar, text="Edit…", command=self._edit_task)
        self.btn_edit_task.pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Claim", command=self._claim_task).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Unclaim", command=self._unclaim_task).pack(side="left", padx=(6, 0))
        self.btn_delete_task = ttk.Button(bar, text="Delete", command=self._delete_task)
        self.btn_delete_task.pack(side="left", padx=(6, 0))
        self.task_status_combo.bind("<<ComboboxSelected>>", lambda _e: self.load_tasks())
        self.task_type_combo.bind("<<ComboboxSelected>>", lambda _e: self.load_tasks())

        frame, self.tasks_tree = _make_tree(
            tab, ("status", "priority", "type", "title", "assignee", "aisle", "due", "id"),
            ("Status", "Priority", "Type", "Title", "Assignee", "Aisle", "Due", "ID"),
            (95, 70, 120, 290, 140, 110, 95, 45), height=8,
        )
        frame.pack(fill="both", expand=True)
        self.tasks_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_task_select())

        detail = tk.LabelFrame(tab, text="Selected task", padx=8, pady=6)
        detail.pack(fill="both", expand=True, pady=(8, 0))
        self.task_detail_var = tk.StringVar(value="Select a task to view details and notes.")
        tk.Label(detail, textvariable=self.task_detail_var, justify="left", anchor="w", wraplength=920).pack(fill="x")
        status_row = tk.Frame(detail)
        status_row.pack(fill="x", pady=(4, 4))
        tk.Label(status_row, text="Set status:").pack(side="left")
        self.task_detail_status_var = tk.StringVar(value="Open")
        self.task_detail_status_combo = ttk.Combobox(status_row, textvariable=self.task_detail_status_var, state="readonly", width=16,
                                                      values=[STATUS_LABELS[s] for s in TASK_STATUSES])
        self.task_detail_status_combo.pack(side="left", padx=(4, 6))
        self.btn_apply_status = ttk.Button(status_row, text="Apply status", command=self._apply_task_status)
        self.btn_apply_status.pack(side="left")
        note_frame, self.notes_tree = _make_tree(
            detail, ("author", "time", "body"), ("Author", "Time", "Note"),
            (130, 140, 600), height=5,
        )
        note_frame.pack(fill="both", expand=True, pady=(4, 4))
        note_form = tk.Frame(detail)
        note_form.pack(fill="x")
        tk.Label(note_form, text="Note (use @username to mention):").pack(anchor="w")
        self.note_text = tk.Text(note_form, height=3, wrap="word")
        self.note_text.pack(fill="x", pady=(2, 4))
        note_btns = tk.Frame(note_form)
        note_btns.pack(fill="x")
        ttk.Button(note_btns, text="Post note", command=self._post_note).pack(side="left")
        tk.Label(note_btns, text="Mention:").pack(side="left", padx=(12, 4))
        self.mention_var = tk.StringVar()
        self.mention_combo = ttk.Combobox(note_btns, textvariable=self.mention_var, state="readonly", width=22)
        self.mention_combo.pack(side="left")
        ttk.Button(note_btns, text="Insert @", command=self._insert_mention).pack(side="left", padx=(4, 0))
        self.btn_delete_note = ttk.Button(note_btns, text="Delete selected note", command=self._delete_note)
        self.btn_delete_note.pack(side="right")

    def _build_activity_tab(self):
        tab = tk.Frame(self.notebook, padx=8, pady=8)
        self.notebook.add(tab, text="Activity")
        bar = tk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="Refresh activity", command=self.load_activity).pack(side="left")
        tk.Label(bar, text="Relevant to your accessible aisles (latest 100)", fg="#666666").pack(side="left", padx=(10, 0))
        frame, self.activity_tree = _make_tree(
            tab, ("time", "actor", "action", "aisle", "target", "detail"),
            ("Time", "Actor", "Action", "Aisle", "Target", "Detail"),
            (140, 130, 130, 120, 110, 380), height=18,
        )
        frame.pack(fill="both", expand=True)

    def _build_users_tab(self):
        tab = tk.Frame(self.notebook, padx=8, pady=8)
        self._users_tab_frame = tab
        self.notebook.add(tab, text="Users / aisles")
        bar = tk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="Refresh users", command=self.load_users).pack(side="left")
        ttk.Button(bar, text="New user…", command=self._new_user).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Edit user…", command=self._edit_user).pack(side="left", padx=(6, 0))
        tk.Label(bar, text="Admin only — roles, per-aisle read/write/manage, email notifications", fg="#666666").pack(side="left", padx=(10, 0))
        frame, self.users_tree = _make_tree(
            tab, ("username", "display", "role", "active", "restricted", "email", "aisles"),
            ("Username", "Display name", "Role", "Active", "Aisle scope", "Email", "Aisles / access"),
            (120, 150, 90, 65, 120, 190, 330), height=18,
        )
        frame.pack(fill="both", expand=True)

    def _build_access_tab(self):
        tab = tk.Frame(self.notebook, padx=8, pady=8)
        self._access_tab_frame = tab
        self.notebook.add(tab, text="Access log")
        bar = tk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="Refresh access log", command=self.load_access_log).pack(side="left")
        tk.Label(bar, text="Show:").pack(side="left", padx=(10, 4))
        self.access_kind_var = tk.StringVar(value="Site access + changes")
        self.access_kind_combo = ttk.Combobox(
            bar, textvariable=self.access_kind_var, state="readonly", width=24,
            values=["Site access + changes", "Site access only", "Changes only"],
        )
        self.access_kind_combo.pack(side="left")
        self.access_kind_combo.bind("<<ComboboxSelected>>", lambda _e: self.load_access_log())
        tk.Label(bar, text="Filter:").pack(side="left", padx=(10, 4))
        self.access_search_var = tk.StringVar()
        self.access_search_entry = ttk.Entry(bar, textvariable=self.access_search_var, width=24)
        self.access_search_entry.pack(side="left")
        self.access_search_entry.bind("<Return>", lambda _e: self.load_access_log())
        ttk.Button(bar, text="Apply filter", command=self.load_access_log).pack(side="left", padx=(4, 0))
        self.access_status_var = tk.StringVar(value="Admin only — site access + global changes")
        tk.Label(bar, textvariable=self.access_status_var, fg="#666666").pack(side="left", padx=(10, 0))
        frame, self.access_tree = _make_tree(
            tab, ("time", "source", "actor", "role", "action", "target", "detail"),
            ("Time", "Source", "User / actor", "Role", "Action", "Page / target", "Details"),
            (140, 90, 130, 80, 160, 160, 380), height=18,
        )
        frame.pack(fill="both", expand=True)

    # -- identity / permission helpers --------------------------------------
    @property
    def identity(self):
        return self.client.identity

    def _can_manage_tasks(self):
        ident = self.identity or {}
        perms = ident.get("permissions") or {}
        if "canManageTasks" in perms:
            return bool(perms.get("canManageTasks"))
        return str((ident.get("user") or {}).get("role") or "") in ("admin", "manager")

    def _can_manage_users(self):
        ident = self.identity or {}
        perms = ident.get("permissions") or {}
        if "canManageUsers" in perms:
            return bool(perms.get("canManageUsers"))
        return str((ident.get("user") or {}).get("role") or "") == "admin"

    def _can_update_task_status(self, task):
        if self._can_manage_tasks():
            return True
        u = (self.identity or {}).get("user") or {}
        uname = str(u.get("username") or "").lower()
        return bool(task.get("assignee_username") and str(task.get("assignee_username")).lower() == uname)

    def _after_identity_change(self, refresh=True):
        ident = self.identity
        if not ident:
            self.login_container.pack(fill="both", expand=True)
            self.main_container.pack_forget()
            self.user_var.set("Not signed in")
            self.status_var.set(self.client.last_error or "")
            if self.on_identity:
                self.on_identity(None)
            return
        user = ident.get("user") or {}
        role = str(user.get("role") or "readonly")
        name = display_name_from_identity(ident) or username_from_identity(ident) or "User"
        suffix = " · last-known identity (offline / sign in required)" if not self.client.signed_in else ""
        scope = f"{len(ident.get('aisles') or [])} assigned aisle(s)" if ident.get("aisles_restricted") else "all aisles"
        self.user_var.set(f"{name} · {ROLE_LABELS.get(role, role)} · {scope}{suffix}")
        self.status_var.set(self.client.last_error if not self.client.signed_in else "Connected")
        self.login_container.pack_forget()
        self.main_container.pack(fill="both", expand=True)
        self.btn_new_task.configure(state="normal" if self._can_manage_tasks() else "disabled")
        self.btn_edit_task.configure(state="normal" if self._can_manage_tasks() else "disabled")
        self.btn_delete_task.configure(state="normal" if self._can_manage_tasks() else "disabled")
        try:
            state_val = "normal" if role in ("admin", "manager") else "disabled"
            self.btn_price_batches.configure(state=state_val)
            self.btn_categories.configure(state=state_val)
        except Exception:
            pass
        # Show/hide Users and Access log tabs for admins
        try:
            present = str(self._users_tab_frame) in [str(t) for t in self.notebook.tabs()]
            if self._can_manage_users():
                if not present:
                    self.notebook.add(self._users_tab_frame, text="Users / aisles")
            elif present:
                self.notebook.forget(self._users_tab_frame)
        except Exception:
            pass
        try:
            present = str(self._access_tab_frame) in [str(t) for t in self.notebook.tabs()]
            if self._can_manage_users():
                if not present:
                    self.notebook.add(self._access_tab_frame, text="Access log")
            elif present:
                self.notebook.forget(self._access_tab_frame)
        except Exception:
            pass
        if self.on_identity:
            self.on_identity(ident)
        if refresh:
            self.refresh_all()

    def _open_price_batches(self):
        user = (self.identity or {}).get("user") or {}
        if str(user.get("role") or "readonly") not in ("admin", "manager"):
            self._set_status("Price batches require a manager or admin account.")
            return
        try:
            if getattr(self, "price_window", None) is not None and self.price_window.winfo_exists():
                self.price_window.lift()
                self.price_window.refresh_all()
                return
        except tk.TclError:
            pass
        import price_batches_ui
        self.price_window = price_batches_ui.open_price_batches_window(
            self, client=self.client, identity=self.identity, on_identity=self.on_identity)

    def _open_category_changes(self):
        user = (self.identity or {}).get("user") or {}
        if str(user.get("role") or "readonly") not in ("admin", "manager"):
            self._set_status("Category approval requires a manager or admin account.")
            return
        try:
            if getattr(self, "category_window", None) is not None and self.category_window.winfo_exists():
                self.category_window.lift()
                self.category_window.load()
                return
        except tk.TclError:
            pass
        import category_changes_ui
        self.category_window = category_changes_ui.open_category_changes_window(
            self, client=self.client, identity=self.identity)

    def _show_login(self):
        self.login_container.pack(fill="both", expand=True)
        self.main_container.pack_forget()
        self.login_error_var.set(self.client.last_error or "")

    def _logout(self):
        if not messagebox.askyesno("Log out", "Log out of the workflow account on this computer?", parent=self):
            return
        self.client.logout()
        self.identity_cleared = True
        self._after_identity_change(refresh=False)

    # -- data loaders -------------------------------------------------------
    def _preamble(self):
        ident = self.identity or {}
        role = str((ident.get("user") or {}).get("role") or "readonly")
        perms = ident.get("permissions") or {}
        db_map = {}
        for d in self.users_data.get("databases") if isinstance(self.users_data, dict) else []:
            db_map[d.get("slug")] = d.get("label") or d.get("slug")
        return ident

    def _aithe(self, slug):
        if not slug:
            return "Store-wide"
        for a in (self.identity or {}).get("aisles") or []:
            if a.get("slug") == slug:
                return a.get("label") or slug
        return str(slug)

    def _set_status(self, text):
        self.status_var.set(text)

    def refresh_all(self):
        if not self.identity:
            return
        if not getattr(self.client, "signed_in", False):
            restore = getattr(self.client, "restore", None)
            if callable(restore):
                try:
                    restore()
                except Exception:
                    pass
                if getattr(self.client, "signed_in", False):
                    self._after_identity_change(refresh=False)
        try:
            self.directory = self.client.directory()
        except WorkflowError as exc:
            self._set_status(str(exc))
        self.mention_combo.configure(values=[f"{u.get('username')}" for u in self.directory])
        self.load_inbox()
        self.load_tasks()
        self.load_activity()
        if self._can_manage_users():
            self.load_users()
            self.load_access_log()

    def load_inbox(self):
        if not self.identity:
            return
        try:
            data = self.client.inbox(limit=100, unread_only=not bool(self.inbox_show_read_var.get()))
        except WorkflowError as exc:
            self._set_status(str(exc))
            return
        self.inbox_data = data
        for iid in self.inbox_tree.get_children():
            self.inbox_tree.delete(iid)
        self.inbox_task_by_iid = {}
        for n in data.get("notifications") or []:
            kind = str(n.get("kind") or "activity")
            iid = f"n{n.get('id')}"
            self.inbox_tree.insert("", "end", iid=iid, values=(
                KIND_LABELS.get(kind, kind), str(n.get("created_at") or "")[:19].replace("T", " "),
                str(n.get("title") or ""), str(n.get("actor_name") or "System"),
            ))
            if n.get("task_id"):
                self.inbox_task_by_iid[iid] = n.get("task_id")
        self.unread_var.set(f"{data.get('unread_count', 0)} unread")
        self.notebook.tab(0, text=f"Inbox ({data.get('unread_count', 0)})" if data.get("unread_count") else "Inbox")
        self._set_status("Connected" if self.client.signed_in else (self.client.last_error or "Last-known identity"))

    def load_tasks(self):
        if not self.identity:
            return
        status_map = {
            "Active tasks (not finished)": "active", "Open": "open", "In progress": "in_progress",
            "Blocked": "blocked", "Finished tasks": "done", "All tasks": "all",
        }
        status = status_map.get(self.task_status_var.get(), "active")
        type_label = self.task_type_var.get()
        task_type = "" if type_label == "All types" else next((k for k, v in TYPE_LABELS.items() if v == type_label), "")
        try:
            data = self.client.list_tasks(status=status, task_type=task_type, include_done=(status in ("done", "all")))
        except WorkflowError as exc:
            self._set_status(str(exc))
            return
        self.tasks = data.get("tasks") or []
        for iid in self.tasks_tree.get_children():
            self.tasks_tree.delete(iid)
        for t in self.tasks:
            self.tasks_tree.insert("", "end", iid=str(t["id"]), values=(
                STATUS_LABELS.get(t.get("status"), t.get("status")), PRIORITY_LABELS.get(t.get("priority"), t.get("priority")),
                TYPE_LABELS.get(t.get("task_type"), t.get("task_type")), t.get("title") or "",
                t.get("assignee_name") or t.get("assignee_username") or "Unassigned", self._aithe(t.get("db_slug")),
                t.get("due_date") or "", t.get("id"),
            ))
        if self.current_task:
            keep = str(self.current_task.get("id"))
            if self.tasks_tree.exists(keep):
                self.tasks_tree.selection_set(keep)
        else:
            self.task_detail_var.set("Select a task to view details and notes." if self.tasks else "No tasks in this filter.")
        self.notebook.tab(1, text=f"Tasks ({len(self.tasks)})" if self.tasks else "Tasks")

    def load_activity(self):
        if not self.identity:
            return
        try:
            entries = self.client.activity(limit=100)
        except WorkflowError as exc:
            self._set_status(str(exc))
            return
        for iid in self.activity_tree.get_children():
            self.activity_tree.delete(iid)
        for e in entries:
            self.activity_tree.insert("", "end", values=(
                str(e.get("at") or "")[:19].replace("T", " "), e.get("actor") or "System",
                e.get("action") or "", self._aithe(e.get("db_slug")), e.get("target") or "", e.get("detail") or "",
            ))

    def load_access_log(self):
        if not self.identity or not self._can_manage_users():
            return
        kind = {"Site access + changes": "all", "Site access only": "access", "Changes only": "changes"}.get(
            self.access_kind_var.get(), "all")
        query = self.access_search_var.get().strip()
        loader = getattr(self.client, "access_log", None)
        if not callable(loader):
            return
        try:
            data = loader(limit=300, kind=kind, query=query)
        except WorkflowError as exc:
            self._set_status(str(exc))
            return
        for iid in self.access_tree.get_children():
            self.access_tree.delete(iid)
        entries = data.get("entries") or []
        for idx, e in enumerate(entries):
            is_access = e.get("source") == "access"
            action = str(e.get("action") or "")
            if is_access:
                action = "Sign in" if action == "login" else f"Page load ({action})"
            target = str(e.get("page") or e.get("target") or "")
            detail_parts = []
            if not is_access and e.get("db_slug"):
                detail_parts.append(self._aithe(e.get("db_slug")))
            if not is_access and e.get("detail"):
                detail_parts.append(str(e.get("detail")))
            if is_access:
                if e.get("path"):
                    detail_parts.append(str(e.get("path")))
                if e.get("client_ip"):
                    detail_parts.append(f"IP {e.get('client_ip')}")
                if e.get("user_agent"):
                    detail_parts.append(str(e.get("user_agent")))
            if e.get("device"):
                detail_parts.append(f"device {e.get('device')}")
            self.access_tree.insert("", "end", iid=f"a{idx}", values=(
                str(e.get("at") or "")[:19].replace("T", " "),
                "Site access" if is_access else "Change",
                e.get("actor") or "unknown",
                ROLE_LABELS.get(str(e.get("actor_role") or ""), e.get("actor_role") or ""),
                action,
                target,
                " · ".join(detail_parts),
            ))
        counts = data.get("counts") or {}
        self.access_status_var.set(
            f"{int(counts.get('access') or 0)} site access · {int(counts.get('changes') or 0)} changes"
            + (f" · filter: {query}" if query else "")
        )

    def load_users(self):
        if not self.identity or not self._can_manage_users():
            return
        try:
            data = self.client.list_users()
        except WorkflowError as exc:
            self._set_status(str(exc))
            return
        self.users_data = data
        self.users_by_id = {int(u.get("id") or 0): u for u in data.get("users") or []}
        for iid in self.users_tree.get_children():
            self.users_tree.delete(iid)
        for u in data.get("users") or []:
            if u.get("aisles_restricted"):
                scope = "Restricted"
                aisles = ", ".join(f"{a.get('db_slug')} ({a.get('access')})" for a in u.get("aisles") or []) or "none"
            else:
                scope = "Unrestricted"
                aisles = "role defaults"
            self.users_tree.insert("", "end", iid=str(u.get("id")), values=(
                u.get("username") or "", u.get("display_name") or "", ROLE_LABELS.get(u.get("role"), u.get("role")),
                "Yes" if u.get("active") else "No", scope, u.get("email") or "", aisles,
            ))

    # -- inbox actions ------------------------------------------------------
    def _selected_inbox(self):
        sel = self.inbox_tree.selection()
        if not sel or not self.inbox_data:
            return None
        for n in self.inbox_data.get("notifications") or []:
            if f"n{n.get('id')}" == sel[0]:
                return n
        return None

    def _show_inbox_detail(self):
        n = self._selected_inbox()
        if not n:
            return
        text = f"{n.get('title') or ''}\nFrom: {n.get('actor_name') or 'System'} · {n.get('created_at') or ''}\n"
        if n.get("db_slug"):
            text += f"Aisle: {self._aithe(n.get('db_slug'))}\n"
        if n.get("upc"):
            text += f"UPC: {n.get('upc')}\n"
        text += f"\n{n.get('body') or ''}"
        self.inbox_detail.configure(state="normal")
        self.inbox_detail.delete("1.0", "end")
        self.inbox_detail.insert("1.0", text)
        self.inbox_detail.configure(state="disabled")

    def _mark_selected_read(self):
        n = self._selected_inbox()
        if not n:
            return
        try:
            self.client.mark_read([n.get("id")])
            self.load_inbox()
        except WorkflowError as exc:
            self._set_status(str(exc))

    def _mark_all_read(self):
        try:
            self.client.mark_all_read()
            self.load_inbox()
        except WorkflowError as exc:
            self._set_status(str(exc))

    def _open_inbox_task(self):
        sel = self.inbox_tree.selection()
        task_id = self.inbox_task_by_iid.get(sel[0]) if sel else None
        if not task_id:
            return
        self.notebook.select(1)
        self._load_task_detail(int(task_id))

    # -- task actions -------------------------------------------------------
    def _selected_task_id(self):
        sel = self.tasks_tree.selection()
        return int(sel[0]) if sel else None

    def _toggle_finished_tasks(self):
        if self.task_status_var.get() == "Finished tasks":
            self.task_status_var.set("Active tasks (not finished)")
        else:
            self.task_status_var.set("Finished tasks")
        self.load_tasks()

    def _on_task_select(self):
        tid = self._selected_task_id()
        if tid:
            self._load_task_detail(tid)

    def _load_task_detail(self, task_id):
        task = next((t for t in self.tasks if int(t.get("id") or 0) == int(task_id)), None)
        if not task:
            try:
                task = self.client.get_task(int(task_id))
            except WorkflowError as exc:
                self._set_status(str(exc))
                return
        self.current_task = task
        try:
            self.task_notes = self.client.task_notes(int(task_id))
        except WorkflowError as exc:
            self.task_notes = []
            self._set_status(str(exc))
        desc = []
        desc.append(f"#{task.get('id')} · {task.get('title')} [{STATUS_LABELS.get(task.get('status'), task.get('status'))} · {PRIORITY_LABELS.get(task.get('priority'), task.get('priority'))} · {TYPE_LABELS.get(task.get('task_type'), task.get('task_type'))}]")
        desc.append(f"Aisle: {self._aithe(task.get('db_slug'))} · Assignee: {task.get('assignee_name') or task.get('assignee_username') or 'Unassigned'} · Due: {task.get('due_date') or '—'} · UPC: {task.get('upc') or '—'}")
        created = f"Created by {task.get('created_by_name') or task.get('created_by') or 'User'} at {str(task.get('created_at') or '')[:19].replace('T', ' ')}"
        if task.get("completed_by"):
            created += f" · Completed by {task.get('completed_by')} at {str(task.get('completed_at') or '')[:19].replace('T', ' ')}"
        desc.append(created)
        if task.get("description"):
            desc.append(f"\n{task.get('description')}")
        self.task_detail_var.set("\n".join(desc))
        self.task_detail_status_combo.set(STATUS_LABELS.get(task.get("status") or "open", "Open"))
        self.task_detail_status_combo.configure(state="readonly" if self._can_update_task_status(task) else "disabled")
        self.btn_apply_status.configure(state="normal" if self._can_update_task_status(task) else "disabled")
        for iid in self.notes_tree.get_children():
            self.notes_tree.delete(iid)
        for n in self.task_notes:
            self.notes_tree.insert("", "end", iid=str(n.get("id")), values=(
                n.get("author_name") or n.get("author_username") or "User",
                str(n.get("created_at") or "")[:19].replace("T", " "), n.get("body") or "",
            ))

    def _new_task(self):
        if not self._can_manage_tasks():
            return
        aisles = [a for a in ((self.identity or {}).get("aisles") or []) if access_for_slug(self.identity, a.get("slug")) != "none"]
        TaskEditor(self, self.client, self.directory, aisles, on_done=lambda _t: self.refresh_all())

    def _edit_task(self):
        if not self.current_task or not self._can_manage_tasks():
            return
        aisles = [a for a in ((self.identity or {}).get("aisles") or []) if access_for_slug(self.identity, a.get("slug")) != "none"]
        TaskEditor(self, self.client, self.directory, aisles, task=self.current_task, on_done=lambda _t: self.refresh_all())

    def _claim_task(self):
        tid = self._selected_task_id()
        if not tid:
            return
        try:
            self.client.claim_task(tid)
            self.load_tasks()
            self._load_task_detail(tid)
        except WorkflowError as exc:
            self._set_status(str(exc))

    def _unclaim_task(self):
        tid = self._selected_task_id()
        if not tid:
            return
        try:
            self.client.unclaim_task(tid)
            self.load_tasks()
            self._load_task_detail(tid)
        except WorkflowError as exc:
            self._set_status(str(exc))

    def _delete_task(self):
        tid = self._selected_task_id()
        if not tid or not self._can_manage_tasks():
            return
        if not messagebox.askyesno("Delete task", "Delete this task? It will be hidden from the task list.", parent=self):
            return
        try:
            self.client.delete_task(tid)
            if self.current_task and int(self.current_task.get("id") or 0) == tid:
                self.current_task = None
            self._set_status("Task deleted.")
            self.load_tasks()
        except WorkflowError as exc:
            self._set_status(str(exc))

    def _apply_task_status(self):
        if not self.current_task:
            return
        label = self.task_detail_status_var.get()
        key = next((k for k, v in STATUS_LABELS.items() if v == label), None)
        if not key:
            return
        try:
            task = self.client.update_task(int(self.current_task["id"]), {"status": key, "base_rev": int(self.current_task.get("rev") or 0)})
            self.current_task = task
            self._set_status("Task marked finished — use Finished tasks to view completed work."
                             if key == "done" else f"Task status set to {STATUS_LABELS.get(key, key)}.")
            self.load_tasks()
            self._load_task_detail(int(task["id"]))
        except WorkflowError as exc:
            self._set_status(str(exc))

    def _insert_mention(self):
        uname = self.mention_var.get().strip()
        if not uname:
            return
        self.note_text.insert("end", f"@{uname} ")
        self.note_text.focus_set()

    def _post_note(self):
        if not self.current_task:
            return
        body = self.note_text.get("1.0", "end").strip()
        if not body:
            self._set_status("Write a note first.")
            return
        try:
            self.client.add_note(body, task_id=int(self.current_task["id"]))
            self.note_text.delete("1.0", "end")
            self._set_status("Note added.")
            self._load_task_detail(int(self.current_task["id"]))
        except WorkflowError as exc:
            self._set_status(str(exc))

    def _delete_note(self):
        sel = self.notes_tree.selection()
        if not sel:
            return
        if not messagebox.askyesno("Delete note", "Delete the selected note?", parent=self):
            return
        try:
            self.client.delete_note(int(sel[0]))
            self._set_status("Note deleted.")
            if self.current_task:
                self._load_task_detail(int(self.current_task["id"]))
        except WorkflowError as exc:
            self._set_status(str(exc))

    # -- user admin actions -------------------------------------------------
    def _selected_user_id(self):
        sel = self.users_tree.selection()
        return int(sel[0]) if sel else None

    def _new_user(self):
        if not self._can_manage_users():
            return
        if not self.users_data:
            self.load_users()
        UserEditor(self, self.client, (self.users_data or {}).get("databases") or [], on_done=lambda _u: self.load_users())

    def _edit_user(self):
        uid = self._selected_user_id()
        if not uid or not self._can_manage_users():
            return
        user = self.users_by_id.get(uid)
        if not user:
            return
        UserEditor(self, self.client, (self.users_data or {}).get("databases") or [], user=user, on_done=lambda _u: self.load_users())


def open_workflow_window(parent, client=None, on_identity=None, app_name="Store"):
    return WorkflowWindow(parent, client=client, on_identity=on_identity, app_name=app_name)
