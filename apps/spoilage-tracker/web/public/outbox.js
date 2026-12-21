// Shared offline outbox + device label helper (used by /inventory/ and /spoilage/).
// Classic script (no modules) so it loads before each app.js and can also be
// required from Node tests.
(function (root) {
  function defaultStorage() {
    try { return root.localStorage || null; } catch (_) { return null; }
  }

  function defaultOpId() {
    return `op_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  }

  function detectDeviceLabel(storage) {
    const store = storage === undefined ? defaultStorage() : storage;
    let label = "";
    try { label = (store && store.getItem("device_label_v1")) || ""; } catch (_) { label = ""; }
    if (!label) {
      const nav = root.navigator || {};
      const ua = String(nav.userAgent || "");
      const browser = /Edg\//.test(ua) ? "Edge"
        : /Firefox\//.test(ua) ? "Firefox"
          : /Chrome\//.test(ua) ? "Chrome"
            : /Safari\//.test(ua) ? "Safari" : "Browser";
      const os = /Android/.test(ua) ? "Android"
        : /iPhone|iPad/.test(ua) ? "iOS"
          : /Windows/.test(ua) ? "Windows"
            : /Mac OS X/.test(ua) ? "macOS"
              : /Linux/.test(ua) ? "Linux" : "";
      label = ["Web", browser, os].filter(Boolean).join(" ");
      try { if (store) store.setItem("device_label_v1", label); } catch (_) { /* best effort */ }
    }
    const clean = String(label).trim().slice(0, 48);
    return /^[A-Za-z0-9 _.()\-\/]{1,48}$/.test(clean) ? clean : "Web";
  }

  function createOutbox(options) {
    const opts = options || {};
    const key = String(opts.storageKey || "outbox_v1");
    const storage = opts.storage === undefined ? defaultStorage() : opts.storage;
    const makeOpId = typeof opts.makeOpId === "function" ? opts.makeOpId : defaultOpId;
    let busy = false;

    function list() {
      try {
        const raw = storage ? storage.getItem(key) : null;
        const parsed = raw ? JSON.parse(raw) : [];
        return Array.isArray(parsed) ? parsed : [];
      } catch (_) { return []; }
    }

    function save(q) {
      try {
        if (storage) storage.setItem(key, JSON.stringify(q || []));
        return true;
      } catch (_) { return false; }
    }

    function queue(method, path, body) {
      const oid = (body && body.op_id) || makeOpId();
      const op = { op_id: oid, method, path, body: { ...(body || {}), op_id: oid } };
      const q = list();
      q.push(op);
      save(q);
      return op;
    }

    /**
     * Send queued ops FIFO via apiFn(path, {method, body}).
     * - Success: remove op, keep going.
     * - Offline / 401 / no status: stop and keep the remaining queue.
     * - Other 4xx: drop the op (it will never succeed) and continue.
     * - 5xx/other: stop and keep the remaining queue for retry.
     */
    async function flush(apiFn, hooks) {
      const h = hooks || {};
      if (busy) return { synced: 0, ops: [], error: null, remaining: list(), skipped: true };
      busy = true;
      const done = [];
      let synced = 0;
      let error = null;
      try {
        const q = list();
        while (q.length) {
          const op = q[0];
          try {
            const res = await apiFn(op.path, { method: op.method, body: op.body });
            q.shift();
            save(q);
            synced += 1;
            const record = { op, result: res, dropped: false };
            done.push(record);
            if (h.onSynced) await h.onSynced(op, res);
          } catch (err) {
            if (err && (err.offline || err.status === 401 || !err.status)) { error = err; break; }
            if (err && err.status >= 400 && err.status < 500) {
              q.shift();
              save(q);
              const record = { op, result: null, dropped: true, error: err };
              done.push(record);
              if (h.onDropped) await h.onDropped(op, err);
              continue;
            }
            error = err;
            break;
          }
        }
      } finally {
        busy = false;
      }
      return { synced, ops: done, error, remaining: list(), skipped: false };
    }

    return { list, save, queue, flush, clear() { save([]); }, storageKey: key };
  }

  const api = { create: createOutbox, deviceLabel: detectDeviceLabel };
  root.SpoiledOutbox = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
