import test from "node:test";
import assert from "node:assert/strict";

await import("../public/outbox.js");
const { create: createOutbox, deviceLabel } = globalThis.SpoiledOutbox;

function memoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(k) { return map.has(k) ? map.get(k) : null; },
    setItem(k, v) { map.set(k, String(v)); },
    removeItem(k) { map.delete(k); },
    dump() { return Object.fromEntries(map.entries()); },
  };
}

test("outbox queue attaches a stable op_id (preserving a provided one) and persists", () => {
  const storage = memoryStorage();
  const outbox = createOutbox({ storageKey: "test_outbox", storage });
  const first = outbox.queue("POST", "/api/inventory/scan",
    { db: "chips", upc: "111111111111", quantity_delta: 1 });
  assert.match(first.op_id, /^op_/);
  assert.equal(first.body.op_id, first.op_id);
  assert.equal(first.method, "POST");
  assert.equal(first.path, "/api/inventory/scan");

  const second = outbox.queue("PATCH", "/api/inventory/products/111111111111?db=chips",
    { title: "Mine", op_id: "op_fixed_123" });
  assert.equal(second.op_id, "op_fixed_123");
  assert.equal(second.body.op_id, "op_fixed_123");

  // A fresh instance reads the same persisted queue.
  const again = createOutbox({ storageKey: "test_outbox", storage });
  assert.equal(again.list().length, 2);
  assert.deepEqual(again.list().map((o) => o.op_id),
    [first.op_id, "op_fixed_123"]);
});

test("flush sends queued ops FIFO and clears them as they succeed", async () => {
  const storage = memoryStorage();
  const outbox = createOutbox({ storageKey: "q", storage });
  outbox.queue("POST", "/a", { n: 1 });
  outbox.queue("PATCH", "/b", { n: 2 });
  outbox.queue("DELETE", "/c", { n: 3 });
  const sent = [];
  const synced = [];
  const res = await outbox.flush(async (path, opts) => {
    sent.push([path, opts.method, opts.body.n, opts.body.op_id]);
    return { ok: true, path };
  }, { onSynced: (op) => synced.push(op.path) });
  assert.equal(res.skipped, false);
  assert.equal(res.synced, 3);
  assert.equal(res.error, null);
  assert.equal(res.remaining.length, 0);
  assert.deepEqual(sent.map((x) => [x[0], x[1], x[2]]),
    [["/a", "POST", 1], ["/b", "PATCH", 2], ["/c", "DELETE", 3]]);
  assert.equal(sent.every((x) => String(x[3]).startsWith("op_")), true);
  assert.deepEqual(synced, ["/a", "/b", "/c"]);
  assert.equal(outbox.list().length, 0);
});

test("flush drops 4xx ops and continues, but stops and keeps queue when offline/401/5xx", async () => {
  {
    const storage = memoryStorage();
    const outbox = createOutbox({ storageKey: "q", storage });
    outbox.queue("POST", "/bad", { n: 1 }); // 400 -> dropped
    outbox.queue("POST", "/good", { n: 2 });
    const dropped = [];
    const res = await outbox.flush(async (path) => {
      if (path === "/bad") {
        const err = new Error("bad input");
        err.status = 400;
        throw err;
      }
      return { ok: true };
    }, { onDropped: (op) => dropped.push(op.path) });
    assert.equal(res.synced, 1);
    assert.equal(res.remaining.length, 0);
    assert.deepEqual(dropped, ["/bad"]);
    assert.equal(res.ops.length, 2);
    assert.equal(res.ops[0].dropped, true);
  }
  for (const failure of [
    { offline: true },
    { status: 401 },
    { status: 503 },
  ]) {
    const storage = memoryStorage();
    const outbox = createOutbox({ storageKey: "q", storage });
    outbox.queue("POST", "/first", { n: 1 });
    outbox.queue("POST", "/second", { n: 2 });
    const res = await outbox.flush(async (path) => {
      if (path === "/first") {
        const err = new Error("stop");
        Object.assign(err, failure);
        throw err;
      }
      return { ok: true };
    });
    assert.equal(res.synced, 0, JSON.stringify(failure));
    assert.notEqual(res.error, null);
    assert.equal(res.remaining.length, 2, JSON.stringify(failure));
    assert.equal(outbox.list()[0].path, "/first");
  }
});

test("offline retry reuses the same op_id so the server dedupes a replay", async () => {
  const storage = memoryStorage();
  const outbox = createOutbox({ storageKey: "q", storage });
  const queued = outbox.queue("POST", "/api/inventory/scan",
    { db: "chips", upc: "111111111111", quantity_delta: 1 });
  const seenOpIds = new Map();
  const calls = [];
  let applied = 0;
  let networkDroppedOnce = false;
  const api = async (path, opts) => {
    const opId = opts.body.op_id;
    calls.push(opId);
    // Server idempotency cache: a repeated op_id returns the cached response.
    if (seenOpIds.has(opId)) return seenOpIds.get(opId);
    applied += 1;
    const result = { ok: true, applied: true };
    seenOpIds.set(opId, result);
    if (!networkDroppedOnce) {
      networkDroppedOnce = true;
      const err = new Error("connection reset after server applied");
      err.offline = true;
      throw err;
    }
    return result;
  };
  const first = await outbox.flush(api);
  assert.equal(first.synced, 0);
  assert.notEqual(first.error, null);
  assert.equal(first.remaining.length, 1);
  assert.equal(outbox.list()[0].op_id, queued.op_id);

  const second = await outbox.flush(api);
  assert.equal(second.synced, 1);
  assert.equal(second.remaining.length, 0);
  assert.equal(applied, 1, "server applied the op only once");
  assert.deepEqual(calls, [queued.op_id, queued.op_id]);
});

test("concurrent flush calls do not double-send the queue", async () => {
  const storage = memoryStorage();
  const outbox = createOutbox({ storageKey: "q", storage });
  outbox.queue("POST", "/slow", { n: 1 });
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let apiCalls = 0;
  const api = async () => {
    apiCalls += 1;
    await gate;
    return { ok: true };
  };
  const p1 = outbox.flush(api);
  const p2 = await outbox.flush(api);
  assert.equal(p2.skipped, true);
  assert.equal(apiCalls, 1);
  assert.equal(outbox.list().length, 1);
  release();
  const r1 = await p1;
  assert.equal(r1.synced, 1);
  assert.equal(r1.remaining.length, 0);
});

test("save/clear and deviceLabel sanitize and persist labels", () => {
  const storage = memoryStorage();
  const outbox = createOutbox({ storageKey: "q", storage });
  outbox.save([{ op_id: "op_1" }]);
  assert.equal(outbox.list().length, 1);
  outbox.clear();
  assert.equal(outbox.list().length, 0);

  assert.equal(deviceLabel(storage), "Web Browser");
  storage.setItem("device_label_v1", "Front Counter PC");
  assert.equal(deviceLabel(storage), "Front Counter PC");
  storage.setItem("device_label_v1", "Bad <device>*");
  assert.equal(deviceLabel(storage), "Web");
});
