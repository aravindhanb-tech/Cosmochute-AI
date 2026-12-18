import { test } from "node:test";
import assert from "node:assert/strict";
import { SseParser, challengeFor, createPkcePair, randomString } from "../../dist/index.js";

test("PKCE S256 matches the RFC 7636 appendix B test vector", async () => {
  assert.equal(await challengeFor("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"), "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
});

test("PKCE verifiers are 43-128 unreserved characters and unique", async () => {
  const p = await createPkcePair();
  assert.match(p.verifier, /^[A-Za-z0-9\-._~]{64}$/);
  assert.equal(p.method, "S256");
  assert.notEqual(randomString(43), randomString(43));
  assert.throws(() => randomString(42), RangeError);
});

test("SSE: fields, multi-line data, comments, ids, retry, CRLF and split chunks", () => {
  const p = new SseParser();
  const stream = "retry: 3000\r\n: heartbeat\r\n\r\nid: 7\r\nevent: turn_progress\r\ndata: {\"a\":\r\ndata: 1}\r\n\r\nevent: x\ndata: y\n\n";
  const msgs = [];
  for (const ch of stream) msgs.push(...p.push(ch)); // one character at a time
  assert.deepEqual(msgs, [
    { event: "turn_progress", data: "{\"a\":\n1}", id: "7" },
    { event: "x", data: "y", id: "7" },
  ]);
  assert.equal(p.retryMs, 3000);
  assert.equal(p.lastEventId, "7");
});

test("SSE: a message without data is ignored, and an incomplete one is held back", () => {
  const p = new SseParser();
  assert.deepEqual(p.push("event: only\n\n"), []);
  assert.deepEqual(p.push("data: half"), []);
  assert.deepEqual(p.push("\n\n"), [{ event: "message", data: "half", id: undefined }]);
});

test("the first load of a stored session notifies listeners (signed in or not)", async () => {
  const { CosmoAuth, memoryStore } = await import("../../dist/index.js");
  const a = new CosmoAuth({ baseUrl: "http://127.0.0.1:9", store: memoryStore() });
  const seen = [];
  a.onChange((s) => seen.push(s));
  assert.equal(a.snapshot(), undefined);
  await Promise.all([a.session(), a.session()]);
  assert.deepEqual(seen, [null], "one notification, even with concurrent loads");
  assert.equal(a.snapshot(), null);
});
