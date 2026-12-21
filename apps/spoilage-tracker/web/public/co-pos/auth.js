// Shared auth/login helper for /co-pos pages (same session cookie as /spoilage/).
export function defaultPermissions(role) {
  const r = role || "readonly";
  return {
    role: r, canRead: true, canExport: true,
    canManageDatabases: r === "admin", canAddCategory: r === "admin",
    canEditProductMetadata: r === "admin", canDeleteInventory: r === "admin",
    canRelookup: r === "admin", canSyncWrite: r === "admin", canManageUsers: r === "admin",
    canWriteInventory: r === "admin" || r === "staff",
    canAmendInventory: r === "admin" || r === "staff",
    canWriteSpoilage: r === "admin" || r === "staff", canDeleteSpoilage: r === "admin",
    canManageRecipients: r === "admin", canSendReportEmail: r === "admin",
  };
}

function normalizeSession(data) {
  const user = (data && data.user) || {};
  const role = user.role || (data && data.permissions && data.permissions.role) || "readonly";
  return {
    authenticated: true,
    must_change_password: Boolean(data && data.must_change_password),
    user, role,
    permissions: (data && data.permissions) || defaultPermissions(role),
  };
}

export function roleLabel(role) {
  return role === "admin" ? "Admin (read/write)" : (role === "staff" ? "Staff (write)" : "Read-only");
}

export function initAuth({ title, subtitle = "", onReady, onLogout } = {}) {
  const $ = (id) => document.getElementById(id);
  const state = { authed: false, session: null };
  let readyCallback = onReady || (() => {});

  function showLogin(message = "") {
    state.authed = false;
    $("loginView")?.classList.remove("hidden");
    $("appView")?.classList.add("hidden");
    $("loginForm")?.classList.remove("hidden");
    $("changePwForm")?.classList.add("hidden");
    if ($("loginTitle") && title) $("loginTitle").textContent = title;
    if ($("loginSub") && subtitle) $("loginSub").textContent = subtitle;
    if ($("loginError")) $("loginError").textContent = message;
    if ($("loginPassword")) $("loginPassword").value = "";
    setTimeout(() => ($("loginUsername")?.value ? $("loginPassword") : $("loginUsername"))?.focus(), 30);
  }

  function showChangePasswordView(data) {
    state.authed = false;
    state.session = normalizeSession(data);
    $("loginView")?.classList.remove("hidden");
    $("appView")?.classList.add("hidden");
    $("loginForm")?.classList.add("hidden");
    $("changePwForm")?.classList.remove("hidden");
    if ($("loginUsername")) $("loginUsername").value = state.session.user?.username || $("loginUsername")?.value || "";
    setTimeout(() => $("newPassword")?.focus(), 30);
  }

  function showApp(session) {
    state.authed = true;
    state.session = session;
    $("loginView")?.classList.add("hidden");
    $("appView")?.classList.remove("hidden");
    if ($("userBadge")) {
      $("userBadge").textContent = `${session.user.display_name || session.user.username || "User"} · ${roleLabel(session.role)}`;
    }
    readyCallback(session);
  }

  async function api(path, options = {}) {
    const opts = { credentials: "same-origin", ...options };
    opts.headers = { "content-type": "application/json", "x-device": "co-pos-web", ...(options.headers || {}) };
    if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
    let res;
    try { res = await fetch(path, opts); }
    catch (_) { const e = new Error("Offline or server unreachable."); e.offline = true; throw e; }
    const ct = res.headers.get("content-type") || "";
    let data = null;
    if (ct.includes("application/json")) {
      try { data = await res.json(); } catch (_) { /* ignore */ }
    } else {
      data = await res.text();
    }
    if (!res.ok) {
      const msg = (data && typeof data === "object" && (data.message || data.error)) || `Request failed (${res.status})`;
      const err = new Error(msg);
      err.status = res.status;
      err.data = data;
      if (res.status === 401 && path !== "/api/login") showLogin("Your session expired — sign in again.");
      if (res.status === 403 && data && data.error === "must_change_password" && path !== "/api/login") {
        showChangePasswordView({ user: state.session?.user || {}, permissions: state.session?.permissions });
      }
      throw err;
    }
    return data;
  }

  $("loginForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if ($("loginError")) $("loginError").textContent = "";
    const username = ($("loginUsername")?.value || "").trim();
    const password = $("loginPassword")?.value || "";
    try {
      const data = await api("/api/login", { method: "POST", body: { username, password } });
      if ($("loginPassword")) $("loginPassword").value = "";
      const session = normalizeSession(data);
      if (session.must_change_password) showChangePasswordView(data);
      else showApp(session);
    } catch (err) {
      if ($("loginError")) $("loginError").textContent = err.message || "Login failed.";
    }
  });

  $("changePwForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if ($("changePwError")) $("changePwError").textContent = "";
    const pw = $("newPassword")?.value || "";
    const pw2 = $("newPasswordConfirm")?.value || "";
    if (pw.length < 6) { if ($("changePwError")) $("changePwError").textContent = "Password must be at least 6 characters."; return; }
    if (pw !== pw2) { if ($("changePwError")) $("changePwError").textContent = "Passwords do not match."; return; }
    try {
      const data = await api("/api/change-password", { method: "POST", body: { new_password: pw, confirm_password: pw2 } });
      if ($("newPassword")) $("newPassword").value = "";
      if ($("newPasswordConfirm")) $("newPasswordConfirm").value = "";
      showApp({ ...normalizeSession(data), must_change_password: false });
    } catch (err) {
      if ($("changePwError")) $("changePwError").textContent = err.message || "Could not change password.";
    }
  });

  $("logoutBtn")?.addEventListener("click", async () => {
    try { await api("/api/logout", { method: "POST" }); } catch (_) { /* ignore */ }
    if (onLogout) onLogout();
    else showLogin("");
  });

  async function start() {
    try {
      const s = await api("/api/session");
      if (s && s.authenticated) {
        if (s.must_change_password) showChangePasswordView(s);
        else showApp(normalizeSession(s));
      } else showLogin("");
    } catch (err) {
      showLogin(err.offline ? "Offline — could not reach the server." : "");
    }
  }

  return {
    api, start,
    session: () => state.session,
    setOnReady(fn) { readyCallback = fn; },
    logout: async () => { try { await api("/api/logout", { method: "POST" }); } catch (_) {} showLogin(""); },
    requireAuth: () => state.authed,
  };
}
