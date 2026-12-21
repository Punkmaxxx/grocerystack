"""Desktop price-batches window: staged SRP/Cost changes, approval, scheduled
effective dates, auto/manual apply and rollback. Shared by both desktop apps."""
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

from workflow_client import WorkflowClient, WorkflowError, ROLE_LABELS
from workflow_client import display_name_from_identity, username_from_identity

STATUS_LABELS = {"draft": "Draft", "approved": "Approved — ready", "scheduled": "Scheduled",
                 "applied": "Applied", "rolled_back": "Rolled back", "applying": "Applying…"}
RESULT_LABELS = {"pending": "Pending", "applied": "Applied", "noop": "No change", "missing": "Missing",
                 "conflict": "Skipped (conflict)", "rolled_back": "Rolled back"}


def money(v):
    if v is None or v == "":
        return "—"
    try:
        return f"${float(v):.2f}"
    except (TypeError, ValueError):
        return str(v)


def _parse_price(raw):
    text = str(raw or "").strip()
    if text == "":
        return None
    try:
        val = float(text)
    except ValueError:
        raise ValueError("New SRP/Cost must be numbers (or blank to leave unchanged).")
    if val < 0:
        raise ValueError("Prices cannot be negative.")
    return val


class PriceBatchesWindow(tk.Toplevel):
    def __init__(self, parent, client=None, identity=None, on_identity=None):
        super().__init__(parent)
        self.api = client or WorkflowClient()
        self.identity = identity
        self.on_identity = on_identity
        self.batches = []
        self.detail = None
        self.can_approve = False
        self.title("Price batches — staged SRP/Cost changes")
        self.geometry("1120x760")
        self.minsize(950, 640)
        self._build_ui()
        self.load_list()

    def _role(self):
        return str(rpa_user(self.identity).get("role") or "readonly")

    def _can_manage(self):
        return self._role() in ("admin", "manager")

    def _is_admin(self):
        return self._role() == "admin"

    def _build_ui(self):
        top = tk.Frame(self, padx=14, pady=8)
        top.pack(fill="x")
        user = rpa_user(self.identity)
        name = display_name_from_identity(self.identity) or username_from_identity(self.identity) or "Not signed in"
        role = ROLE_LABELS.get(str(user.get("role") or ""), str(user.get("role") or ""))
        self.user_var = tk.StringVar(value=f"{name} · {role}" if user else name)
        tk.Label(top, textvariable=self.user_var, font=("TkDefaultFont", 12, "bold")).pack(side="left")
        self.status_var = tk.StringVar(value="")
        tk.Label(top, textvariable=self.status_var, fg="#666666").pack(side="left", padx=(12, 0))
        ttk.Button(top, text="Close", command=self.destroy).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.refresh_all).pack(side="right", padx=(0, 6))

        self.content = tk.Frame(self)
        self.content.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.list_frame = tk.Frame(self.content)
        self.detail_frame = tk.Frame(self.content)
        self._build_list()
        self._build_detail()
        self.list_frame.pack(fill="both", expand=True)

    def _build_list(self):
        bar = tk.Frame(self.list_frame)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Button(bar, text="New batch draft…", command=self._new_batch).pack(side="left")
        ttk.Button(bar, text="Refresh", command=self.load_list).pack(side="left", padx=(6, 0))
        tk.Label(bar, text="Draft → approve → scheduled/approved → auto-apply when due → rollback",
                 fg="#666666").pack(side="left", padx=(12, 0))
        frame = tk.Frame(self.list_frame)
        frame.pack(fill="both", expand=True)
        self.list_tree = ttk.Treeview(frame, columns=("id", "status", "title", "effective", "lines", "by", "updated"),
                                      show="headings", selectmode="browse")
        for col, label, width in (("id", "#", 45), ("status", "Status", 130), ("title", "Title", 300),
                                  ("effective", "Effective", 105), ("lines", "Lines", 55),
                                  ("by", "Created by", 130), ("updated", "Updated", 150)):
            self.list_tree.heading(col, text=label)
            self.list_tree.column(col, width=width, anchor="w")
        vs = ttk.Scrollbar(frame, orient="vertical", command=self.list_tree.yview)
        self.list_tree.configure(yscrollcommand=vs.set)
        self.list_tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        self.list_tree.bind("<Double-1>", lambda _e: self._open_selected())

    def _build_detail(self):
        bar = tk.Frame(self.detail_frame)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="← All batches", command=self._back).pack(side="left")
        self.detail_title_var = tk.StringVar(value="Batch")
        tk.Label(bar, textvariable=self.detail_title_var, font=("TkDefaultFont", 12, "bold")).pack(side="left", padx=(12, 0))
        self.detail_status_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.detail_status_var, fg="#666666").pack(side="left", padx=(12, 0))
        self.action_bar = tk.Frame(self.detail_frame)
        self.action_bar.pack(fill="x", pady=(0, 4))
        self.btn_approve = ttk.Button(self.action_bar, text="Approve", command=lambda: self._action("approve"))
        self.btn_apply = ttk.Button(self.action_bar, text="Apply now", command=lambda: self._action("apply"))
        self.btn_rollback = ttk.Button(self.action_bar, text="Roll back", command=lambda: self._action("rollback"))
        self.action_hint = tk.StringVar(value="")
        tk.Label(self.action_bar, textvariable=self.action_hint, fg="#666666").pack(side="left", padx=(8, 0))

        form = tk.Frame(self.detail_frame)
        form.pack(fill="x", pady=(4, 6))
        self.title_var = tk.StringVar()
        self.date_var = tk.StringVar()
        self.note_var = tk.StringVar()
        tk.Label(form, text="Title").grid(row=0, column=0, sticky="w")
        self.title_entry = ttk.Entry(form, textvariable=self.title_var, width=52)
        self.title_entry.grid(row=0, column=1, sticky="ew", padx=(6, 12), pady=2)
        tk.Label(form, text="Effective date (YYYY-MM-DD)").grid(row=1, column=0, sticky="w")
        self.date_entry = ttk.Entry(form, textvariable=self.date_var, width=18)
        self.date_entry.grid(row=1, column=1, sticky="w", padx=(6, 12), pady=2)
        tk.Label(form, text="Note").grid(row=2, column=0, sticky="w")
        self.note_entry = ttk.Entry(form, textvariable=self.note_var, width=52)
        self.note_entry.grid(row=2, column=1, sticky="ew", padx=(6, 12), pady=2)
        self.btn_save_header = ttk.Button(form, text="Save header", command=self._save_header)
        self.btn_save_header.grid(row=3, column=1, sticky="w", padx=(6, 12), pady=4)
        form.columnconfigure(1, weight=1)

        lf = tk.Frame(self.detail_frame)
        lf.pack(fill="both", expand=True, pady=(4, 6))
        cols = ("aisle", "upc", "title", "base", "new", "result")
        self.lines_tree = ttk.Treeview(lf, columns=cols, show="headings", selectmode="browse", height=8)
        for col, label, width in (("aisle", "Aisle", 90), ("upc", "UPC", 120), ("title", "Product", 220),
                                  ("base", "Base SRP / Cost", 120), ("new", "New SRP / Cost", 120),
                                  ("result", "Result", 230)):
            self.lines_tree.heading(col, text=label)
            self.lines_tree.column(col, width=width, anchor="w")
        vs = ttk.Scrollbar(lf, orient="vertical", command=self.lines_tree.yview)
        self.lines_tree.configure(yscrollcommand=vs.set)
        self.lines_tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")

        self.add_frame = tk.Frame(self.detail_frame)
        self.add_frame.pack(fill="x", pady=(4, 0))
        tk.Label(self.add_frame, text="Add line:").pack(side="left")
        self.aisle_var = tk.StringVar()
        self.aisle_combo = ttk.Combobox(self.add_frame, textvariable=self.aisle_var, state="readonly", width=22, values=[])
        self.aisle_combo.pack(side="left", padx=(4, 6))
        tk.Label(self.add_frame, text="UPC").pack(side="left")
        self.upc_entry = ttk.Entry(self.add_frame, width=16)
        self.upc_entry.pack(side="left", padx=(4, 6))
        tk.Label(self.add_frame, text="New SRP").pack(side="left")
        self.srp_entry = ttk.Entry(self.add_frame, width=8)
        self.srp_entry.pack(side="left", padx=(4, 6))
        tk.Label(self.add_frame, text="New Cost").pack(side="left")
        self.cost_entry = ttk.Entry(self.add_frame, width=8)
        self.cost_entry.pack(side="left", padx=(4, 6))
        self.btn_add_line = ttk.Button(self.add_frame, text="Add line", command=self._add_line)
        self.btn_add_line.pack(side="left", padx=(4, 6))
        self.btn_remove_line = ttk.Button(self.add_frame, text="Remove selected", command=self._remove_line)
        self.btn_remove_line.pack(side="left")

    # -- data ---------------------------------------------------------------
    def load_list(self):
        if not self._can_manage():
            self._set_status("Price batches require a manager or admin account.")
            return
        try:
            data = self.api.list_price_batches()
        except WorkflowError as exc:
            self._set_status(str(exc)); return
        self.batches = data.get("batches") or []
        self.can_approve = bool(data.get("can_approve"))
        for iid in self.list_tree.get_children():
            self.list_tree.delete(iid)
        for b in self.batches:
            self.list_tree.insert("", "end", iid=str(b.get("id")), values=(
                b.get("id"), STATUS_LABELS.get(str(b.get("status")), str(b.get("status"))), b.get("title") or "",
                b.get("effective_date") or "—", b.get("line_count", 0),
                b.get("created_by_name") or b.get("created_by_username") or "—",
                str(b.get("updated_at") or "")[:19].replace("T", " "),
            ))
        auto = data.get("auto_applied") or []
        self._set_status(f"Connected · {len(self.batches)} batch(es)" + (f" · auto-applied {auto}" if auto else ""))

    def refresh_all(self):
        self.load_list()
        if self.detail and self.detail.get("id"):
            self.load_detail(self.detail.get("id"))

    def _open_selected(self):
        sel = self.list_tree.selection()
        if not sel:
            return
        self.load_detail(int(sel[0]))

    def _back(self):
        self.detail = None
        self.detail_frame.pack_forget()
        self.list_frame.pack(fill="both", expand=True)
        self.load_list()

    def load_detail(self, batch_id):
        try:
            data = self.api.get_price_batch(int(batch_id))
        except WorkflowError as exc:
            self._set_status(str(exc)); return
        self.detail = data.get("batch") or None
        if not self.detail:
            return
        self.can_approve = bool(data.get("can_approve"))
        self.list_frame.pack_forget()
        self.detail_frame.pack(fill="both", expand=True)
        self._render_detail()

    def _draft(self):
        return bool(self.detail and self.detail.get("status") == "draft")

    def _render_detail(self):
        b = self.detail
        self.detail_title_var.set(f"Batch #{b.get('id')} · {b.get('title') or ''}")
        self.detail_status_var.set(STATUS_LABELS.get(str(b.get("status")), str(b.get("status"))))
        self.title_var.set(b.get("title") or "")
        self.date_var.set(b.get("effective_date") or "")
        self.note_var.set(b.get("note") or "")
        editable = self._draft()
        state = "normal" if editable else "disabled"
        for w in (self.title_entry, self.date_entry, self.note_entry, self.btn_save_header):
            w.configure(state=state)
        for iid in self.lines_tree.get_children():
            self.lines_tree.delete(iid)
        for l in b.get("lines") or []:
            self.lines_tree.insert("", "end", iid=str(l.get("id")), values=(
                l.get("db_slug"), l.get("upc"), l.get("title") or "—",
                f"{money(l.get('base_srp'))} / {money(l.get('base_cost'))}",
                f"{money(l.get('new_srp'))} / {money(l.get('new_cost'))}",
                RESULT_LABELS.get(str(l.get("result")), str(l.get("result") or "")) +
                (f" — {l.get('result_detail')}" if l.get("result_detail") else ""),
            ))
        for w in (self.btn_approve, self.btn_apply, self.btn_rollback):
            w.pack_forget()
        status = b.get("status")
        if status == "draft" and self._is_admin():
            self.btn_approve.pack(side="left")
        if status == "approved" and self._is_admin():
            self.btn_apply.pack(side="left", padx=(6, 0))
        if status == "applied" and self._is_admin():
            self.btn_rollback.pack(side="left")
        if status == "scheduled":
            self.action_hint.set(f"Auto-applies on {b.get('effective_date')} when due." + (" Apply now available when due." if self._is_admin() else ""))
            if self._is_admin() and str(b.get("effective_date") or "") <= __import__("datetime").date.today().isoformat():
                self.btn_apply.pack(side="left")
        elif status == "applied":
            self.action_hint.set("Rollback restores previous SRP/Cost unless changed since apply.")
        elif status == "rolled_back":
            self.action_hint.set(f"Rolled back by {b.get('rolled_back_by') or '—'} · {str(b.get('rolled_back_at') or '')[:19].replace('T',' ')}")
        elif not self._is_admin():
            self.action_hint.set("Admin approval/apply/rollback required.")
        else:
            self.action_hint.set("")
        self.add_frame.pack_forget()
        if editable:
            self.add_frame.pack(fill="x", pady=(4, 0))
            aisles = [a for a in ((self.identity or {}).get("aisles") or [])]
            labels = []
            for a in aisles:
                role = self._role()
                access = str(a.get("access") or "")
                if role != "admin" and access not in ("write", "manage"):
                    continue
                labels.append(f"{a.get('label') or a.get('slug')} [{a.get('slug')}]")
            combo_labels = ["Auto-detect aisle (by UPC)"] + labels
            self.aisle_combo.configure(values=combo_labels)
            if self.aisle_var.get() not in combo_labels:
                self.aisle_var.set("Auto-detect aisle (by UPC)")
        self._set_status("Connected")

    def _selected_line_id(self):
        sel = self.lines_tree.selection()
        return int(sel[0]) if sel else None

    def _set_status(self, msg):
        self.status_var.set(msg or "")

    # -- actions ------------------------------------------------------------
    def _new_batch(self):
        title = simpledialog.askstring("New price batch", "Batch title:", parent=self)
        if not title or not title.strip():
            return
        try:
            batch = self.api.create_price_batch({"title": title.strip(), "lines": []})
        except (WorkflowError, ValueError) as exc:
            self._set_status(str(exc)); return
        if batch and batch.get("id"):
            self.load_list()
            self.load_detail(int(batch["id"]))
            self._set_status(f"Draft #{batch['id']} created — add price lines below.")

    def _save_header(self):
        if not self.detail or not self._draft():
            return
        payload = {"title": self.title_var.get().strip(), "effective_date": self.date_var.get().strip(),
                   "note": self.note_var.get().strip(), "base_rev": self.detail.get("rev")}
        try:
            batch = self.api.update_price_batch(self.detail["id"], payload)
        except WorkflowError as exc:
            self._set_status(str(exc))
            if getattr(exc, "status", 0) == 409:
                self.load_detail(self.detail["id"])
            return
        if batch:
            self.detail = batch
            self._render_detail()
            self._set_status("Batch header saved.")

    def _add_line(self):
        if not self.detail or not self._draft():
            return
        label = self.aisle_var.get().strip()
        slug = ""
        if label and not label.startswith("Auto-detect"):
            slug = label.split("[", 1)[1].rstrip("]") if "[" in label and "]" in label else label
        try:
            new_srp = _parse_price(self.srp_entry.get())
            new_cost = _parse_price(self.cost_entry.get())
            if new_srp is None and new_cost is None:
                raise ValueError("Set a new SRP and/or new Cost.")
            payload = {"base_rev": self.detail.get("rev"), "add_lines": [{
                "db_slug": slug, "upc": self.upc_entry.get().strip(), "new_srp": new_srp, "new_cost": new_cost,
            }]}
            batch = self.api.update_price_batch(self.detail["id"], payload)
        except (WorkflowError, ValueError) as exc:
            self._set_status(str(exc))
            if getattr(exc, "status", 0) == 409 and self.detail:
                self.load_detail(self.detail["id"])
            return
        if batch:
            self.detail = batch
            self.upc_entry.delete(0, "end"); self.srp_entry.delete(0, "end"); self.cost_entry.delete(0, "end")
            self._render_detail(); self._set_status("Line added.")

    def _remove_line(self):
        line_id = self._selected_line_id()
        if not line_id or not self.detail:
            return
        try:
            batch = self.api.update_price_batch(self.detail["id"], {
                "base_rev": self.detail.get("rev"), "remove_line_ids": [line_id],
            })
        except WorkflowError as exc:
            self._set_status(str(exc)); return
        if batch:
            self.detail = batch; self._render_detail(); self._set_status("Line removed.")

    def _action(self, action):
        if not self.detail:
            return
        if action == "apply" and not messagebox.askyesno("Apply price batch", "Apply this price batch to inventory products now?", parent=self):
            return
        if action == "rollback" and not messagebox.askyesno("Roll back price batch", "Roll back this applied batch? Lines changed on products since apply are skipped.", parent=self):
            return
        try:
            data = self.api.price_batch_action(self.detail["id"], action)
        except WorkflowError as exc:
            self._set_status(str(exc))
            self.load_detail(self.detail["id"])
            return
        if data.get("batch"):
            self.detail = data["batch"]; self._render_detail()
        if action == "approve":
            self._set_status(f"Approved — {STATUS_LABELS.get(self.detail.get('status'), self.detail.get('status'))}.")
        elif action == "apply":
            self._set_status(f"Applied: {data.get('applied', 0)} line(s) changed, {data.get('skipped', 0)} skipped.")
        elif action == "rollback":
            self._set_status(f"Rolled back: {data.get('restored', 0)} line(s) restored, {data.get('skipped', 0)} skipped.")


def rpa_user(identity):
    return (identity or {}).get("user") or {}


def open_price_batches_window(parent, client=None, identity=None, on_identity=None):
    return PriceBatchesWindow(parent, client=client, identity=identity, on_identity=on_identity)
