import test from "node:test";
import assert from "node:assert/strict";

import {
  issueSession, verifySessionToken, getAuth, SESSION_COOKIE,
} from "../src/util.js";

function fakeDbGetAuthEnv(secret, row) {
  return {
    SESSION_SECRET: secret,
    SYNC_TOKEN: "",
    APP_PASSWORD: "legacy-secret",
    DB: {
      prepare(sql) {
        assert.match(sql, /SELECT id, username, display_name, role/);
        return {
          bind(uid) {
            return {
              async first() {
                assert.equal(Number(uid), Number(row && row.id));
                return row;
              },
            };
          },
        };
      },
    },
  };
}

function cookieRequest(token) {
  return new Request("https://example.test/api/session", {
    headers: { Cookie: `${SESSION_COOKIE}=${encodeURIComponent(token)}` },
  });
}

test("session tokens are v3, signed, and reject tampering", async () => {
  const env = { SESSION_SECRET: "test-secret" };
  const token = await issueSession(env, { id: 7, legacy: 0, password_hash: "abc", password_salt: "def" });
  assert.equal(token.split(".")[0], "v3");
  const parsed = await verifySessionToken(env, token);
  assert.equal(parsed.uid, 7);
  assert.equal(typeof parsed.ver, "string");
  assert.equal(parsed.ver.length, 16);
  assert.equal(await verifySessionToken({ SESSION_SECRET: "other" }, token), null);
  assert.equal(await verifySessionToken(env, token.replace(/^v3\./, "v2.")), null);
  assert.equal(await verifySessionToken(env, `${token}x`), null);
});

test("changing a user's password invalidates older session cookies", async () => {
  const secret = "test-secret";
  const before = { id: 5, username: "zack", display_name: "Zack", role: "staff", active: 1, must_change_password: 0, legacy: 0, password_hash: "oldhash", password_salt: "salt1" };
  const token = await issueSession({ SESSION_SECRET: secret }, before);
  const req = cookieRequest(token);
  const auth = await getAuth(req, fakeDbGetAuthEnv(secret, before));
  assert.equal(auth.username, "zack");
  const after = { ...before, password_hash: "newhash", password_salt: "salt2" };
  assert.equal(await getAuth(req, fakeDbGetAuthEnv(secret, after)), null);
  const newToken = await issueSession({ SESSION_SECRET: secret }, after);
  assert.notEqual(newToken.split(".")[3], token.split(".")[3]);
});

test("rotating the legacy APP_PASSWORD invalidates legacy admin sessions", async () => {
  const secret = "test-secret";
  const legacy = { id: 1, username: "admin", display_name: "Admin", role: "admin", active: 1, must_change_password: 0, legacy: 1, password_hash: "", password_salt: "" };
  const envBefore = fakeDbGetAuthEnv(secret, legacy);
  envBefore.APP_PASSWORD = "old-legacy";
  const token = await issueSession(envBefore, legacy);
  assert.equal((await getAuth(cookieRequest(token), envBefore)).username, "admin");
  const envAfter = fakeDbGetAuthEnv(secret, legacy);
  envAfter.APP_PASSWORD = "new-legacy";
  assert.equal(await getAuth(cookieRequest(token), envAfter), null);
});
