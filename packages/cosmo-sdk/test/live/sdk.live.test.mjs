// Live end-to-end tests: the built SDK (dist/) against the real Cosmo HTTP server started by eval/live/backend_harness.py
// (strict sign-in, Cedar + OpenFGA checks, LangGraph kernel, durable approvals, SSE). No Docker, no model calls, no mocks
// inside the SDK or the server: every call below crosses a real socket.
import { after, before, describe, test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline";
import Ajv2020 from "ajv/dist/2020.js";
import { CosmoApiError, CosmoAuth, CosmoAuthError, CosmoClient, blocksOf, memoryStore } from "../../dist/index.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(here, "../../../..");
const SCHEMA = JSON.parse(readFileSync(path.join(ROOT, "schemas/ui_blocks.schema.json"), "utf8"));
const ajv = new Ajv2020({ strict: false, allErrors: true });
const validateTurn = ajv.compile({ $defs: SCHEMA.$defs, $ref: "#/$defs/TurnResponse" });
const validateEvent = ajv.compile({ $defs: SCHEMA.$defs, anyOf: ["WorkflowAlert", "ApprovalPendingEvent", "ApprovalCommittedEvent", "TurnProgress"].map((d) => ({ $ref: `#/$defs/${d}` })) });

function python() {
  if (process.env.COSMO_PYTHON) return process.env.COSMO_PYTHON;
  for (const p of [".venv/Scripts/python.exe", ".venv/bin/python"]) if (existsSync(path.join(ROOT, p))) return path.join(ROOT, p);
  return process.platform === "win32" ? "python" : "python3";
}

let proc, baseUrl, codes, eventId;
const commits = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(pred, ms = 8000, what = "condition") {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (pred()) return;
    await sleep(25);
  }
  assert.fail(`timed out waiting for ${what}`);
}
function assertTurn(t) {
  assert.ok(validateTurn(t), `TurnResponse violates schemas/ui_blocks.schema.json: ${ajv.errorsText(validateTurn.errors)}`);
  const text = JSON.stringify(t).toLowerCase();
  assert.doesNotMatch(t.answer_markdown, /\bgate\b|\bgated\b/i, "no internal jargon in the answer");
  assert.doesNotMatch(text, /"(tts|speak|speaker|audio_url|voice_reply)"/, "no speech output anywhere in the contract");
}

before(async () => {
  proc = spawn(python(), [path.join(ROOT, "eval/live/backend_harness.py")], { cwd: ROOT, stdio: ["pipe", "pipe", "pipe"], env: { ...process.env, PYTHONUNBUFFERED: "1" } });
  let stderr = "";
  proc.stderr.on("data", (d) => (stderr += d));
  const ready = new Promise((resolve, reject) => {
    proc.on("exit", (c) => reject(new Error(`backend exited (${c}) before it was ready:\n${stderr.slice(-3000)}`)));
    createInterface({ input: proc.stdout }).on("line", (line) => {
      if (line.startsWith("READY ")) resolve(JSON.parse(line.slice(6)));
      else if (line.startsWith("COMMIT ")) commits.push(JSON.parse(line.slice(7)));
    });
  });
  const info = await Promise.race([ready, sleep(120000).then(() => Promise.reject(new Error("backend did not start in 120 s")))]);
  baseUrl = `http://127.0.0.1:${info.port}`;
  codes = info.ms_codes;
  eventId = info.event_id;
});

after(() => {
  proc?.stdin.end();
  setTimeout(() => proc?.kill(), 3000).unref();
});

function signedOutClient() {
  return new CosmoClient({ baseUrl, auth: new CosmoAuth({ baseUrl, store: memoryStore() }) });
}

let auth, client;

describe("sign-in (Microsoft one-time code -> Cosmo session)", () => {
  test("every endpoint refuses a caller with no session (fail-closed)", async () => {
    const c = signedOutClient();
    await assert.rejects(c.sendTurn({ message: "what's on my calendar today" }), (e) => e instanceof CosmoApiError && (e.status === 401 || e.status === 403));
    await assert.rejects(c.listApprovals(), (e) => e instanceof CosmoApiError && (e.status === 401 || e.status === 403));
    const statuses = [];
    const sub = c.subscribeStream({ onStatus: (s) => statuses.push(s) });
    await sub.closed;
    assert.deepEqual(statuses.at(-1), "closed", "the stream stops instead of retrying without a session");
  });

  test("a forged token is refused", async () => {
    const forged = new CosmoAuth({ baseUrl, store: memoryStore() });
    await forged["save"]({ kind: "cosmo", token: "eyJzdWIiOiJsaXZlLXRlc3RlciIsImV4cCI6OTk5OTk5OTk5OX0.deadbeef", expiresAt: 9999999999 });
    const c = new CosmoClient({ baseUrl, auth: forged });
    await assert.rejects(c.sendTurn({ message: "hello" }), (e) => e instanceof CosmoApiError && (e.status === 401 || e.status === 403));
  });

  test("the one-time code signs in once, and only once", async () => {
    auth = new CosmoAuth({ baseUrl, store: memoryStore() });
    const changes = [];
    auth.onChange((s) => changes.push(s?.kind ?? null));
    const s = await auth.completeBackendSignIn(`http://localhost:5173/?ms_code=${encodeURIComponent(codes[0])}`);
    assert.equal(s.kind, "cosmo");
    assert.ok(s.expiresAt > Date.now() / 1000 + 60, "token carries its expiry");
    assert.equal(s.user?.user_id, "live-tester");
    assert.deepEqual(changes, ["cosmo"], "onChange hook fired");
    await assert.rejects(new CosmoAuth({ baseUrl }).completeBackendSignIn(codes[0]), CosmoAuthError, "a used code cannot be replayed");
    client = new CosmoClient({ baseUrl, auth });
  });
});

describe("turns (POST /api/turn)", () => {
  let threadId;
  test("daily brief + pending approvals: calendar and approvals, no documents, no Sources", async () => {
    const t = await client.sendTurn({ message: "Summarize today's brief and pending approvals" });
    assertTurn(t);
    threadId = t.thread_id;
    const tools = t.tool_run.calls.map((c) => c.tool);
    assert.ok(tools.includes("calendar.meetings"), `calendar read (got ${tools})`);
    assert.ok(tools.includes("approvals.pending"), `approval queue read (got ${tools})`);
    assert.ok(!tools.some((x) => x.startsWith("sharepoint.") || x.startsWith("index.")), "no document search");
    assert.deepEqual(t.sources, [], "Sources only for real documents");
    const [brief] = blocksOf(t, "daily_brief");
    assert.ok(brief, "daily_brief block");
    assert.equal(brief.meetings[0]?.event_id, eventId, "the meeting keeps its Graph event id");
    assert.match(t.answer_markdown, /Propulsion Readiness Review/);
    assert.ok(t.trace_id && t.turn_id, "trace and turn ids");
  });

  test("'what about the meeting, explain' resolves to that meeting's full details", async () => {
    const t = await client.sendTurn({ message: "what about the meeting explain to me ?", threadId });
    assertTurn(t);
    assert.equal(t.thread_id, threadId);
    const tools = t.tool_run.calls.map((c) => c.tool);
    assert.deepEqual(tools, ["calendar.get_meeting_details"], "a direct lookup, not a new ±7-day list");
    const [m] = blocksOf(t, "meeting_detail");
    assert.ok(m, "meeting_detail block");
    assert.equal(m.event_id, eventId);
    assert.equal(m.organizer.email, "jamie@example.test");
    assert.equal(m.recurrence, "Weekly on Wed (every 2 weeks)");
    assert.deepEqual(
      Object.fromEntries(m.attendees.map((a) => [a.name, a.rsvp])),
      { "Avery Example": "Accepted", "Casey Example": "Declined", "Quinn Example": "Tentative" },
    );
    assert.equal(m.join_url, "https://teams.example.test/l/meetup-join/propulsion");
    assert.deepEqual(m.agenda, []);
    assert.match(m.agenda_note, /no agenda/i, "says plainly that the invite has no agenda");
    assert.deepEqual(t.sources, [], "calendar answers never show document Sources");
    assert.equal(t.active_source, "calendar");
  });

  test("a document question shows the excerpt and its real Source", async () => {
    const t = await client.sendTurn({ message: "In SharePoint, what does the EX-PRP-002 propulsion spec say about valve response?" });
    assertTurn(t);
    const [ex] = blocksOf(t, "docling_excerpt");
    assert.ok(ex, "docling_excerpt block");
    assert.equal(ex.excerpts[0]?.section, "Section 4.2");
    assert.deepEqual(ex.tables[0]?.columns, ["Valve", "Response (ms)"]);
    assert.equal(t.sources.length, 1);
    assert.equal(t.sources[0].title, "EX-PRP-002 Propulsion Spec.pdf");
    assert.equal(t.sources[0].revision, "C");
    assert.equal(t.sources[0].origin, "sharepoint");
  });

  test("Teams, GitLab and WayPoint answers render their own blocks with no Sources", async () => {
    for (const [message, type] of [
      ["show my recent Teams messages", "teams_summary"],
      ["list open GitLab merge requests", "gitlab_mr_status"],
      ["what changed recently in WayPoint requirements", "waypoint_milestone"],
    ]) {
      const t = await client.sendTurn({ message });
      assertTurn(t);
      assert.ok(blocksOf(t, type).length === 1, `${message} -> ${type} (got ${t.ui_blocks.map((b) => b.type)})`);
      assert.deepEqual(t.sources, [], `${type}: no document Sources`);
      for (const c of t.tool_run.calls) assert.ok(c.server.startsWith("mcp_"), `tool run names its MCP server (${c.tool} -> ${c.server})`);
    }
  });

  test("an empty message is refused before any request", async () => {
    await assert.rejects(client.sendTurn({ message: "   " }), CosmoApiError);
  });
});

describe("live stream (GET /api/stream, SSE)", () => {
  test("turn progress arrives live, schema-valid, for the turn just sent", async () => {
    const events = [];
    const statuses = [];
    const sub = client.subscribeStream({ onEvent: (e) => events.push(e), onStatus: (s) => statuses.push(s) }, { alerts: false });
    await until(() => statuses.includes("open"), 8000, "stream open");
    const t = await client.sendTurn({ message: "what's on my calendar today" });
    await until(() => events.some((e) => e.event === "turn_progress" && e.turn_id === t.turn_id && e.stage === "done"), 8000, "turn_progress done");
    const mine = events.filter((e) => e.turn_id === t.turn_id).map((e) => e.stage);
    assert.deepEqual(mine, ["started", "done"]);
    for (const e of events) assert.ok(validateEvent(e), `event violates schema: ${ajv.errorsText(validateEvent.errors)}`);
    sub.close();
    await sub.closed;
  });

  test("after the connection drops, the client reconnects and resumes without losing or repeating events", async () => {
    // a real TCP proxy in front of the backend, so the connection can be cut mid-stream
    const sockets = new Set();
    const proxy = net.createServer((client) => {
      const upstream = net.connect(Number(new URL(baseUrl).port), "127.0.0.1");
      sockets.add(client).add(upstream);
      client.pipe(upstream).pipe(client);
      const drop = () => (client.destroy(), upstream.destroy());
      client.on("error", drop).on("close", drop);
      upstream.on("error", drop).on("close", drop);
    });
    await new Promise((r) => proxy.listen(0, "127.0.0.1", r));
    const viaProxy = new CosmoClient({ baseUrl: `http://127.0.0.1:${proxy.address().port}`, auth });
    const events = [];
    const statuses = [];
    const sub = viaProxy.subscribeStream({ onEvent: (e) => events.push(e), onStatus: (s) => statuses.push(s) }, { alerts: false, minDelayMs: 300, maxDelayMs: 1000 });
    await until(() => statuses.includes("open"), 8000, "stream open");

    const t1 = await client.sendTurn({ message: "what's on my calendar today" });
    await until(() => events.some((e) => e.turn_id === t1.turn_id && e.stage === "done"), 8000, "first turn events");
    const resumeFrom = sub.lastEventId;
    assert.ok(resumeFrom, "the client tracks the last event id");

    for (const s of sockets) s.destroy(); // cut the connection
    sockets.clear();
    const t2 = await client.sendTurn({ message: "what's on my calendar today" }); // published while disconnected
    await until(() => statuses.filter((s) => s === "open").length >= 2, 10000, "reconnected");
    await until(() => events.some((e) => e.turn_id === t2.turn_id && e.stage === "done"), 8000, "missed events replayed");

    assert.ok(statuses.includes("reconnecting"));
    const ids = events.map((e) => `${e.turn_id}:${e.stage}`);
    assert.equal(new Set(ids).size, ids.length, "no event delivered twice");
    assert.deepEqual(events.filter((e) => e.turn_id === t2.turn_id).map((e) => e.stage), ["started", "done"]);
    sub.close();
    await sub.closed;
    await new Promise((r) => proxy.close(r));
  });
});

describe("two-step approval (Inspect Diff -> Approve & Commit, idempotent)", () => {
  let approvalId;
  const events = [];
  let sub;

  test("staging a merge returns a pending approval and announces it live; nothing is committed", async () => {
    const statuses = [];
    sub = client.subscribeStream({ onEvent: (e) => events.push(e), onStatus: (s) => statuses.push(s) }, { alerts: false });
    await until(() => statuses.includes("open"), 8000, "stream open");
    const t = await client.sendTurn({ message: "merge GitLab MR !42" });
    assertTurn(t);
    assert.ok(t.pending_approval, `pending approval (answer: ${t.answer_markdown.slice(0, 200)})`);
    assert.equal(t.pending_approval.tool, "gitlab.merge_mr");
    assert.deepEqual(t.pending_approval.steps, ["Inspect Diff", "Approve & Commit"]);
    approvalId = t.pending_approval.approval_id;
    const [diff] = blocksOf(t, "approval_diff");
    assert.ok(diff && diff.approval_id === approvalId, "approval_diff block");
    await until(() => events.some((e) => e.event === "approval_pending" && e.approval_id === approvalId), 8000, "approval_pending event");
    assert.equal(commits.length, 0, "staging sends nothing");
  });

  test("listApprovals shows it with its idempotency key", async () => {
    const list = await client.listApprovals();
    const mine = list.find((a) => a.approvalId === approvalId || a.approval_id === approvalId);
    assert.ok(mine, "listed");
    assert.equal(mine.tool, "gitlab.merge_mr");
    assert.match(mine.idempotency_key, /^[0-9a-f]{16,}$/);
    assert.equal(mine.diff, "", "the diff is shown only on Inspect");
  });

  test("approval without an on-screen confirmation is refused by the SDK and by the server", async () => {
    await assert.rejects(client.inspectApproval(approvalId, {}), CosmoApiError);
    // straight to the server, bypassing the SDK's own check
    const tok = await auth.getToken();
    const res = await fetch(`${baseUrl}/api/aios/approvals/inspect`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tok}` },
      body: JSON.stringify({ approval_id: approvalId }),
    });
    assert.ok(res.status >= 400, "server refuses an inspect with no on-screen confirmation");
    assert.equal(commits.length, 0);
  });

  test("Approve & Commit before Inspect Diff, or with a different diff, is refused", async () => {
    const [mine] = (await client.listApprovals()).filter((a) => a.approval_id === approvalId);
    await assert.rejects(client.commitApproval(approvalId, mine.idempotency_key, { confirmedOnScreen: true, diffHash: "0".repeat(64), retries: 0 }), CosmoApiError);
    assert.equal(commits.length, 0);
  });

  test("Inspect Diff, then Approve & Commit: committed exactly once, even when retried", async () => {
    const d = await client.inspectApproval(approvalId, { confirmedOnScreen: true });
    assert.match(d.diff, /merge !42/);
    assert.match(d.diff_hash, /^[0-9a-f]{64}$/);
    await assert.rejects(client.commitApproval(approvalId, d.idempotency_key, { confirmedOnScreen: true, diffHash: "f".repeat(64), retries: 0 }), CosmoApiError, "a different diff is refused");

    const first = await client.commitApproval(approvalId, d.idempotency_key, { confirmedOnScreen: true, diffHash: d.diff_hash });
    assert.equal(first.status, "committed");
    assert.equal(first.deduplicated, false);
    const again = await client.commitApproval(approvalId, d.idempotency_key, { confirmedOnScreen: true, diffHash: d.diff_hash });
    assert.equal(again.status, "committed");
    assert.equal(again.deduplicated, true, "the retry is recognised");
    await until(() => commits.length >= 1, 5000, "the commit to reach the tool");
    await sleep(300);
    assert.deepEqual(commits, [{ tool: "gitlab.merge_mr", number: 42 }], "the merge was sent exactly once");

    await until(() => events.some((e) => e.event === "approval_committed" && e.approval_id === approvalId), 8000, "approval_committed event");
    assert.equal(events.find((e) => e.event === "approval_committed").status, "committed");
    assert.ok(!(await client.listApprovals()).some((a) => a.approval_id === approvalId), "no longer pending");
    sub.close();
    await sub.closed;
  });
});

describe("sign-out", () => {
  test("signing out ends the session on the server and in the client", async () => {
    const a2 = new CosmoAuth({ baseUrl, store: memoryStore() });
    await a2.completeBackendSignIn(codes[1]);
    const c2 = new CosmoClient({ baseUrl, auth: a2 });
    await c2.listApprovals();
    const stale = await a2.getToken();
    await a2.signOut();
    assert.equal(await a2.getToken(), null);
    const res = await fetch(`${baseUrl}/api/aios/approvals`, { headers: { Authorization: `Bearer ${stale}` } });
    assert.ok(res.status === 401 || res.status === 403, `the old token no longer works (got ${res.status})`);
  });
});
