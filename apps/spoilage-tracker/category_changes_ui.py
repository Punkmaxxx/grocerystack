"""Desktop category parity + approval window: audit cloud category labels,
preview merge/rename requests, manager submit and admin approve/reject.
Mirrors the web Categories modal (shared by both desktop apps)."""
import tkinter as tk
from tkinter import ttk, messagebox

from workflow_client import WorkflowClient, WorkflowError, ROLE_LABELS
from workflow_client import display_name_from_identity, username_from_identity


class CategoryChangesWindow(tk.Toplevel):
    def __init__(self, parent, client=None, identity=None):
        super().__init__(parent)
        self.api = client or WorkflowClient()
        self.identity = identity
        self.requests = []
        self.audit = None
        self.preview = None
        self.can_approve = False
        self.title("Categories — parity & approval")
        self.geometry("1120x760")
        self.minsize(950, 640)
        self._build_ui()
        self.load()

    def _role(self):
        return str(((self.identity or {}).get("user") or {}).get("role") or "readonly")

    def _is_admin(self):
        return self._role() == "admin"

    def _can_use(self):
        return self._role() in ("admin", "manager")

    def _build_ui(self):
        top = tk.Frame(self, padx=14, pady=8)
        top.pack(fill="x")
        user = (self.identity or {}).get("user") or {}
        name = display_name_from_identity(self.identity) or username_from_identity(self.identity) or "Not signed in"
        role = ROLE_LABELS.get(str(user.get("role") or ""), str(user.get("role") or ""))
        tk.Label(top, text=f"{name} · {role}" if user else name, font=("TkDefaultFont", 12, "bold")).pack(side="left")
        self.status_var = tk.StringVar(value="")
        tk.Label(top, textvariable=self.status_var, fg="#666666").pack(side="left", padx=(12, 0))
        ttk.Button(top, text="Close", command=self.destroy).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.load).pack(side="right", padx=(0, 6))

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.requests_tab = tk.Frame(self.notebook, padx=8, pady=8)
        self.categories_tab = tk.Frame(self.notebook, padx=8, pady=8)
        self.notebook.add(self.requests_tab, text="Approval requests")
        self.notebook.add(self.categories_tab, text="Category audit")
        self._build_requests_tab()
        self._build_categories_tab()
        if not self._can_use():
            self.status_var.set("Category approval requires a manager or admin account.")

    def _build_requests_tab(self):
        form = tk.LabelFrame(self.requests_tab, text="Propose category merge / rename", padx=8, pady=6)
        form.pack(fill="x", pady=(0, 8))
        row = tk.Frame(form); row.pack(fill="x")
        tk.Label(row, text="Source category").pack(side="left")
        self.source_var = tk.StringVar()
        self.source_combo = ttk.Combobox(row, textvariable=self.source_var, state="readonly", width=32, values=[])
        self.source_combo.pack(side="left", padx=(4, 10))
        tk.Label(row, text="Target category").pack(side="left")
        self.target_var = tk.StringVar()
        self.target_entry = ttk.Entry(row, textvariable=self.target_var, width=24)
        self.target_entry.pack(side="left", padx=(4, 10))
        tk.Label(row, text="Note").pack(side="left")
        self.note_var = tk.StringVar()
        self.note_entry = ttk.Entry(row, textvariable=self.note_var, width=36)
        self.note_entry.pack(side="left", padx=(4, 6), fill="x", expand=True)
        btns = tk.Frame(form); btns.pack(fill="x", pady=(6, 0))
        self.btn_preview = ttk.Button(btns, text="Preview change", command=self.do_preview)
        self.btn_preview.pack(side="left")
        self.btn_submit = ttk.Button(btns, text="Submit for approval", command=self.submit_request, state="disabled")
        self.btn_submit.pack(side="left", padx=(6, 0))
        self.preview_var = tk.StringVar(value="Choose a source category and target, then Preview. Nothing changes until an admin approves.")
        tk.Label(form, textvariable=self.preview_var, fg="#444444", justify="left", wraplength=980).pack(anchor="w", pady=(6, 0))

        bar = tk.Frame(self.requests_tab); bar.pack(fill="x", pady=(2, 4))
        tk.Label(bar, text="Requests", font=("TkDefaultFont", 11, "bold")).pack(side="left")
        self.btn_approve = ttk.Button(bar, text="Approve & apply", command=lambda: self.act_on_selected("approve"))
        self.btn_reject = ttk.Button(bar, text="Reject", command=lambda: self.act_on_selected("reject"))
        if self._is_admin():
            self.btn_approve.pack(side="right")
            self.btn_reject.pack(side="right", padx=(0, 6))
        frame = tk.Frame(self.requests_tab); frame.pack(fill="both", expand=True)
        self.req_tree = ttk.Treeview(frame, columns=("id", "change", "status", "products", "by", "note"),
                                     show="headings", selectmode="browse", height=12)
        for col, label, width in (("id", "#", 45), ("change", "Old → New", 300), ("status", "Status", 95),
                                  ("products", "Products", 70), ("by", "Requested by", 140), ("note", "Note", 300)):
            self.req_tree.heading(col, text=label); self.req_tree.column(col, width=width, anchor="w")
        vs = ttk.Scrollbar(frame, orient="vertical", command=self.req_tree.yview)
        self.req_tree.configure(yscrollcommand=vs.set)
        self.req_tree.pack(side="left", fill="both", expand=True); vs.pack(side="right", fill="y")
        self.req_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_request_select())

    def _build_categories_tab(self):
        self.audit_var = tk.StringVar(value="")
        tk.Label(self.categories_tab, textvariable=self.audit_var, fg="#444444", justify="left", wraplength=980).pack(anchor="w", pady=(0, 6))
        frame = tk.Frame(self.categories_tab); frame.pack(fill="both", expand=True)
        self.cat_tree = ttk.Treeview(frame, columns=("name", "count", "registry", "aisles"), show="headings", selectmode="browse")
        for col, label, width in (("name", "Category", 260), ("count", "Products", 80),
                                  ("registry", "In registry", 100), ("aisles", "Aisles (counts)", 520)):
            self.cat_tree.heading(col, text=label); self.cat_tree.column(col, width=width, anchor="w")
        vs = ttk.Scrollbar(frame, orient="vertical", command=self.cat_tree.yview)
        self.cat_tree.configure(yscrollcommand=vs.set)
        self.cat_tree.pack(side="left", fill="both", expand=True); vs.pack(side="right", fill="y")
        self.audit_notes_var = tk.StringVar(value="")
        tk.Label(self.categories_tab, textvariable=self.audit_notes_var, fg="#555555", justify="left", wraplength=980).pack(anchor="w", pady=(6, 0))

    def _set_status(self, msg):
        self.status_var.set(msg or "")

    def load(self):
        if not self._can_use():
            return
        try:
            data = self.api.list_category_changes()
        except WorkflowError as exc:
            self._set_status(str(exc)); return
        self.requests = data.get("requests") or []
        self.audit = data.get("audit") or {}
        self.can_approve = bool(data.get("can_approve"))
        for iid in self.req_tree.get_children():
            self.req_tree.delete(iid)
        for r in self.requests:
            preview = r.get("preview") or {}
            self.req_tree.insert("", "end", iid=str(r.get("id")), values=(
                r.get("id"), f"{r.get('old_name') or ''} → {r.get('new_name') or ''}",
                r.get("status") or "", preview.get("product_count", ""),
                r.get("requested_by_name") or r.get("requested_by_username") or "", r.get("note") or "",
            ))
        cats = self.audit.get("categories") or []
        labels = [f"{c.get('name')} ({c.get('count', 0)} product{'s' if c.get('count', 0) != 1 else ''})" for c in cats]
        self.source_combo.configure(values=labels)
        if labels and self.source_var.get() not in labels:
            self.source_var.set(labels[0])
        for iid in self.cat_tree.get_children():
            self.cat_tree.delete(iid)
        for c in cats:
            aisles = ", ".join(f"{d.get('label')} ({d.get('count')})" for d in c.get("dbs") or [])
            self.cat_tree.insert("", "end", values=(
                c.get("name"), c.get("count", 0), "yes" if c.get("in_registry") else "NO", aisles,
            ))
        missing = self.audit.get("missing_registry") or []
        unused = self.audit.get("unused_registry") or []
        near = self.audit.get("near_variants") or []
        self.audit_var.set(
            f"{len(cats)} categories used · {len(missing)} used but not in registry · "
            f"{len(unused)} unused registry label(s) · {self.audit.get('pending_requests', 0)} pending request(s)"
        )
        self.audit_notes_var.set(
            ("Not in registry: " + ", ".join(missing) + "\n" if missing else "") +
            ("Unused registry labels: " + ", ".join(unused) + "\n" if unused else "") +
            ("Similar names (manual review): " + "; ".join(f"{v.get('a')} ↔ {v.get('b')} ({v.get('reason')})" for v in near) if near else "")
        )
        self._on_request_select()
        self._set_status(f"Connected · {len(self.requests)} request(s)")

    def _selected_request(self):
        sel = self.req_tree.selection()
        if not sel:
            return None
        rid = int(sel[0])
        return next((r for r in self.requests if int(r.get("id") or 0) == rid), None)

    def _on_request_select(self):
        req = self._selected_request()
        admin_ok = self.can_approve and req is not None and req.get("status") == "pending" and self._is_admin()
        try:
            self.btn_approve.configure(state="normal" if admin_ok else "disabled")
            self.btn_reject.configure(state="normal" if admin_ok else "disabled")
        except Exception:
            pass

    def _source_name(self):
        label = self.source_var.get().strip()
        return label.rsplit(" (", 1)[0] if " (" in label else label

    def do_preview(self):
        old_name = self._source_name()
        new_name = self.target_var.get().strip()
        if not old_name or not new_name:
            self._set_status("Choose a source category and enter a target category name.")
            return
        try:
            self.preview = self.api.preview_category_change(old_name, new_name)
        except WorkflowError as exc:
            self.preview = None
            try: self.btn_submit.configure(state="disabled")
            except Exception: pass
            self.preview_var.set(str(exc)); self._set_status(str(exc)); return
        p = self.preview
        aisles = ", ".join(f"{d.get('label')}: {d.get('count')}" for d in p.get("by_db") or [])
        sample = ", ".join(f"{s.get('db_slug')}/{s.get('upc')} {s.get('title')}" for s in (p.get("sample") or [])[:5])
        lines = [
            f"Preview: {p.get('old_name')} → {p.get('new_name')}",
            f"{p.get('product_count', 0)} product(s) across {len(p.get('by_db') or [])} aisle(s)"
            + (f" — {aisles}" if aisles else ""),
            f"Registry: old {'exists' if p.get('old_registry_exists') else 'missing'}"
            + (f" (deleted)" if p.get('old_registry_deleted') else "")
            + f"; target {'exists' if p.get('new_registry_exists') else 'will be created'}"
            + (f" (deleted, will restore)" if p.get('new_registry_deleted') else ""),
        ]
        lines += [f"⚠ {w}" for w in (p.get("warnings") or [])]
        if sample:
            lines.append(f"Sample: {sample}" + (" …" if p.get("product_count", 0) > 5 else ""))
        lines.append("Nothing has changed yet — submit the request, then an admin must approve & apply.")
        self.preview_var.set("\n".join(lines))
        try: self.btn_submit.configure(state="normal")
        except Exception: pass
        self._set_status("Preview ready — nothing changed.")

    def submit_request(self):
        if not self.preview:
            self._set_status("Preview the change first."); return
        old_name = self.preview.get("old_name") or self._source_name()
        new_name = self.preview.get("new_name") or self.target_var.get().strip()
        try:
            req = self.api.create_category_change(old_name, new_name, self.note_var.get().strip())
        except WorkflowError as exc:
            self._set_status(str(exc)); return
        if req:
            self._set_status(f"Request #{req.get('id')} submitted for admin approval.")
            self.btn_submit.configure(state="disabled")
            self.preview = None
            self.load()

    def act_on_selected(self, action):
        req = self._selected_request()
        if not req or req.get("status") != "pending":
            self._set_status("Select a pending request."); return
        if action == "approve":
            if not messagebox.askyesno("Approve category change",
                f"Approve and apply #{req.get('id')}: {req.get('old_name')} → {req.get('new_name')} across ALL active products and aisles?",
                parent=self):
                return
        elif not messagebox.askyesno("Reject category change", f"Reject request #{req.get('id')}? Products stay unchanged.", parent=self):
            return
        try:
            data = self.api.category_change_action(int(req["id"]), action)
        except WorkflowError as exc:
            self._set_status(str(exc)); return
        if action == "approve":
            result = data.get("result") or {}
            msg = f"Applied: {result.get('updated', 0)} product(s) updated across {len(result.get('by_db') or [])} aisle(s)."
        else:
            msg = "Request rejected — product categories unchanged."
        self.load()
        self._set_status(msg)


def open_category_changes_window(parent, client=None, identity=None):
    return CategoryChangesWindow(parent, client=client, identity=identity)
