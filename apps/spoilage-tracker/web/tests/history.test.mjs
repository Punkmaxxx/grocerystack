import test from "node:test";
import assert from "node:assert/strict";
import {
  recordEdit, listRecentHistory, getHistoryRow, handleHistoryList,
  historyUsername, HISTORY_LIMIT_VISIBLE,
} from "../src/history.js";

function fakeEnv(firstResult = null, allResults = []) {
  const calls = [];
  const results = [...allResults];
  const env = {
    DB: {
      prepare(sql) {
        const call = { sql, args: [] };
        calls.push(call);
        const api = {
          bind(...args) { call.args = args; return api; },
          async run() { return { meta: { changes: 1 } }; },
          async all() { return { results: results.shift() || [] }; },
          async first() { return firstResult; },
        };
        return api;
      },
    },
  };
  return { env, calls };
}

test("historyUsername canonicalizes and caps the per-user key", () => {
  assert.equal(historyUsername({ username: "  Zack  " }), "zack");
  assert.equal(historyUsername({}), "unknown");
  assert.equal(historyUsername({ username: "A".repeat(200) }).length, 100);
});

test("recordEdit stores snapshots/changes, lowercases username and prunes", async () => {
  const { env, calls } = fakeEnv();
  await recordEdit(env, {
    app: "inventory", scope: "dairy", auth: { username: "Zack", display_name: "Zack" },
    action: "edit", target: "012000161155", summary: "Edit test",
    before: { title: "A" }, after: { title: "B" }, changes: { title: { before: "A", after: "B" } },
  });
  assert.equal(calls.length, 2);
  assert.match(calls[0].sql, /INSERT INTO edit_history/);
  const args = calls[0].args;
  assert.equal(args[0], "inventory");
  assert.equal(args[1], "dairy");
  assert.equal(args[2], "zack");
  assert.equal(args[4], "edit");
  assert.deepEqual(JSON.parse(args[9]), { title: { before: "A", after: "B" } });
  assert.match(calls[1].sql, /DELETE FROM edit_history/);
  assert.equal(calls[1].args[0], "inventory");
  assert.equal(calls[1].args[2], "zack");
  assert.equal(calls[1].args[6], 20);
});

test("listRecentHistory parses changes and limits to 10 by default", async () => {
  const { env, calls } = fakeEnv(null, [[
    { id: 9, action: "scan", target: "111", summary: "Scan test",
      actor: "Zack", created_at: "2026-12-19T00:00:00Z",
      changes_json: '{"quantity_on_hand":{"before":1,"after":2}}' },
    { id: 8, action: "delete", target: "222", summary: "Delete test",
      actor: "Zack", created_at: "2026-12-19T00:00:00Z", changes_json: "" },
  ]]);
  const entries = await listRecentHistory(env, {
    app: "spoilage", scope: "", auth: { username: "Zack" },
  });
  assert.equal(entries.length, 2);
  assert.equal(entries[0].id, 9);
  assert.deepEqual(entries[0].changes, { quantity_on_hand: { before: 1, after: 2 } });
  assert.deepEqual(entries[1].changes, {});
  assert.equal(calls[0].args[3], HISTORY_LIMIT_VISIBLE);
});

test("handleHistoryList validates app and scopes inventory history by database", async () => {
  const { env } = fakeEnv(null, [[], []]);
  const bad = await handleHistoryList(env, new URL("https://x.test/api/history?app=nope"), { username: "zack" });
  assert.equal(bad.status, 400);
  const { env: env2, calls } = fakeEnv({ "1": 1 }, [[]]);
  const ok = await handleHistoryList(
    env2, new URL("https://x.test/api/history?app=inventory&scope=dairy"), { username: "Zack" });
  assert.equal(ok.status, 200);
  const body = await ok.json();
  assert.equal(body.scope, "dairy");
  assert.equal(body.user.username, "zack");
  assert.equal(body.limit, 10);
  assert.match(calls[0].sql, /inventory_databases/);
  assert.equal(calls[0].args[0], "dairy");
  assert.equal(calls[1].args[1], "dairy");
});

test("getHistoryRow filters by user/app/scope and parses JSON snapshots", async () => {
  const { env, calls } = fakeEnv({
    id: 5, app: "inventory", scope: "dairy", username: "zack",
    action: "edit", target: "111", summary: "Edit",
    before_json: '{"title":"A"}', after_json: '{"title":"B"}',
    changes_json: '{"title":{"before":"A","after":"B"}}',
  });
  const row = await getHistoryRow(env, {
    app: "inventory", scope: "dairy", auth: { username: "Zack" }, id: 5,
  });
  assert.equal(row.id, 5);
  assert.deepEqual(row.before, { title: "A" });
  assert.deepEqual(row.after, { title: "B" });
  assert.equal(calls[0].args[2], "dairy");
  assert.equal(calls[0].args[3], "zack");
});
