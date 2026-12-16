"""Procedural memory (4 layers + Ops): scrubbed traces, deterministic decisive-path synthesis, procedure
graph with sub-skills and gaps, cascading recall with Quartermaster injection (timeout + size cap),
Match/Replay/Record with live preconditions, WRITE pause, savings ledger, audit line per recall, and the
consent switch. Synthetic tools and identities in a throw-away SQLite database; no network.
Run: python eval/test_memory.py"""

import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="pm-test-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "pm-test", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "on", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test",
                   "GITHUB_REPO": "acme/rocket"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "pm_test.db"

from backend.aios import agent, gate, identity, untrusted  # noqa: E402
from backend.aios.gate import Tool  # noqa: E402
from backend.aios.identity import Tier  # noqa: E402
from backend.aios.procedural_memory import graph, ops, recall, scrub, store as pm, synth, targets  # noqa: E402
from backend.aios.procedural_memory.traces import TraceRecorder  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR, OID, TID = "me", str(uuid.uuid4()), str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=TID, upn="tester@example.test", groups=[], profile={})
CALLS = {"lookup": 0, "commit": 0}


def lookup(ctx, a):
    CALLS["lookup"] += 1
    return {"items": [{"ref": "x1"}] if int(a.get("days") or 0) >= 30 else [], "window": f"last {a.get('days')} day(s)"}


def broken(ctx, a):
    raise ValueError("source unavailable")


gate.REGISTRY["test.lookup"] = Tool("test.lookup", Tier.READ, "test", "List items about a topic", handler=lookup)
gate.REGISTRY["test.broken"] = Tool("test.broken", Tier.READ, "test", "A flaky source", handler=broken)
gate.REGISTRY["test.publish"] = Tool("test.publish", Tier.WRITE, "test", "Publish an update",
                                     preview=lambda c, a: {"title": "Publish", "diff": "x", "summary": []},
                                     commit=lambda c, a: CALLS.__setitem__("commit", CALLS["commit"] + 1) or {"done": True})
targets.TARGETS.update({"test.lookup": "test:item:list", "test.broken": "test:flaky:list", "test.publish": "test:update:publish"})
S = agent.Step


def run_once(q, planner_steps, *, retry=True, extra=()):
    """One agent turn the way agent.run drives memory: begin -> (replay | planner) -> finish."""
    sess = ops.begin(ACTOR, PR, q, planner_steps)
    replay = ops.plan_replay(sess, planner_steps, False, S)
    r = agent.Run(ACTOR, PR, recorder=sess.recorder)
    for st in list(replay or planner_steps) + list(extra):
        out = r.call(st, q)
        if retry and not replay and st.tool == "test.lookup" and not (out.get("result") or {}).get("items"):
            r.call(S("test.lookup", {**st.args, "days": 30}, "wider", retry_of="test.lookup"), q)
    return ops.finish(sess, True), r


# ---------------------------------------------------------------- L1 + L2: record and synthesise
pm.set_mode("on", PR.audit_id)
q1 = "Any messages about budget from ops-lead@example.test in C:\\Users\\someone\\notes?"
m1, r1 = run_once(q1, [S("test.lookup", {"days": 7, "topic": ["budget"]}, "plan")], extra=[S("test.broken", {}, "flaky")])
trace = pm.rows("select * from pm_traces order by created_at desc limit 1")[0]
calls = json.loads(trace["calls_json"])
check("L1: every call recorded in order, joined to its result", [c["tool"] for c in calls] == ["test.lookup", "test.lookup", "test.broken"]
      and calls[0]["result"].startswith("items=0") and calls[2]["status"] == "error")
check("L1: scrubbed - no email, local path or topic value stored", "@" not in trace["intent"] and "users" not in trace["intent"].lower()
      and "budget" not in trace["intent"] + trace["calls_json"])
check("L1: topic stored only as a slot", "{topic}" in trace["intent"] and calls[0]["slots"] == {"topic": "{topic}"})
check("L1: objects touched are hashed refs", json.loads(trace["touched_json"]) and "x1" not in trace["touched_json"])
check("L1: real exit code (a failing final step -> partial)", trace["exit_code"] == 1)
check("L2: partial runs are not synthesised", m1["learned"] is None)

q2 = "Any messages about budget?"
m2, _ = run_once(q2, [S("test.lookup", {"days": 7, "topic": ["budget"]}, "plan")])
proc = pm.rows("select * from pm_procedures")[0]
steps = json.loads(proc["steps_json"])
check("L2: decisive path only (the empty 7-day detour dropped)", len(steps) == 1 and steps[0]["const_args"] == {"days": 30})
check("L2: semantic target stored, not just the tool", steps[0]["target"] == "test:item:list")
check("L2: governance metadata (owner, version, expiry)", proc["owner_oid"] == OID and proc["version"] == 1 and proc["expires_at"] > store.now())
check("L2: verification check and exit code recorded", json.loads(proc["verification_json"])["exit_code"] == 0)
check("L2: postconditions describe live state to check", json.loads(proc["postconditions_json"])[0]["expect_status"] == "ok")

# ---------------------------------------------------------------- L4 + Ops: recall and replay
before = CALLS["lookup"]
m3, r3 = run_once("Any messages about thermal?", [S("test.lookup", {"days": 7, "topic": ["thermal"]}, "plan")])
check("L4: exact recall for the same intent with a different topic", m3["stage"] == "exact" and m3["replayed"])
check("Ops: replay uses this question's slot value and the remembered window",
      r3.steps[0]["args"] == {"days": 30, "topic": ["thermal"]} and CALLS["lookup"] - before == 1)
check("Ops: savings recorded vs the no-memory baseline (1 call vs 2)", m3["helped"] and
      pm.rows("select * from pm_recalls where recall_id = ?", (m3["recall_id"],))[0]["baseline_tool_calls"] == 2)
lex = recall.cascade(scrub.intent_template("any new messages about {topic} please", {}))
check("L4: lexical stage catches a re-phrasing", lex is not None and lex.stage in ("lexical", "semantic"))
check("L4: unrelated request does not match", recall.cascade("summarise the thermal vacuum report") is None)
inj = recall.quartermaster(scrub.intent_template(q2, {"budget": "{topic}"}), max_chars=60)
check("L4: Quartermaster block is size-capped", 0 < len(inj.block) <= 60)
orig = recall.cascade
recall.cascade = lambda t: time.sleep(0.3) or orig(t)
t0 = time.perf_counter()
slow = recall.quartermaster("any messages about {topic}", timeout_ms=40)
check("L4: Quartermaster timeout never stalls the run", slow.stage == "timeout" and time.perf_counter() - t0 < 0.2)
recall.cascade = orig

# preconditions against live state (fail-closed)
pid = proc["procedure_id"]
with pm.conn() as c:
    c.execute("update pm_procedures set preconditions_json = ? where procedure_id = ?",
              (json.dumps([{"kind": "connector", "name": "github", "for": "test:item:list"}]), pid))
    c.commit()
ops._connector_ok = lambda name, actor: False
m4, r4 = run_once("Any messages about thermal?", [S("test.lookup", {"days": 7, "topic": ["thermal"]}, "plan")], retry=False)
check("Ops: unmet live precondition -> no replay, planner used", not m4["replayed"] and m4["unmet_preconditions"] == ["github not connected"])
check("Ops: a recall that didn't help is still recorded", pm.rows("select helped, reason from pm_recalls where recall_id = ?",
                                                                   (m4["recall_id"],))[0]["reason"].startswith("preconditions unmet"))
ops._connector_ok = lambda name, actor: True

# targets survive a tool rename
gate.REGISTRY["test.lookup_v2"] = gate.REGISTRY.pop("test.lookup")
targets.TARGETS["test.lookup_v2"] = targets.TARGETS.pop("test.lookup")
tool, how = targets.resolve(steps[0])
check("L3: steps match by what they represent (survive a rename)", tool == "test.lookup_v2" and how == "renamed")
gate.REGISTRY["test.lookup"] = gate.REGISTRY.pop("test.lookup_v2")
targets.TARGETS["test.lookup"] = targets.TARGETS.pop("test.lookup_v2")

# memory refines a plan, it never drops a part of the question (regression: compound request + lexical match)
lexm = recall.Match(pm.rows("select * from pm_procedures where procedure_id = ?", (pid,))[0], "lexical", 0.7)
merged, gaps, used = ops.replay_steps(lexm, [S("test.lookup", {"days": 7, "topic": ["x"]}, "plan"), S("test.publish", {"channel": "y"}, "plan")],
                                      False, S)
check("Ops: partial match merges into the plan; uncovered parts kept and named as gaps",
      [m.tool for m in merged] == ["test.lookup", "test.publish"] and merged[0].args["days"] == 30 and used == 1
      and any("test:update:publish" in g for g in gaps))

# ---------------------------------------------------------------- WRITE steps always pause
_asked = agent.user_asked_for
agent.user_asked_for = lambda tool, q: tool == "test.publish" and q.lower().startswith("publish") or _asked(tool, q)
mw, rw = run_once("Publish the weekly update", [S("test.publish", {"channel": "x"}, "plan")])
again, rw2 = run_once("Publish the weekly update", [S("test.publish", {"channel": "x"}, "plan")])
check("Ops: WRITE step is staged for approval, never committed by replay",
      rw.steps[0]["status"] == "approval_required" and rw2.steps[0]["status"] == "approval_required" and CALLS["commit"] == 0)
check("Ops: a procedure with a WRITE step replays only up to the approval card", again["replayed"] and again["stage"] == "exact")

# ---------------------------------------------------------------- L3 graph
base = {"verification": {"check": "c", "exit_code": 0}, "owner_oid": OID, "expires_at": "2999-01-01 00:00:00", "preconditions": [],
        "postconditions": []}
mk = lambda tgts: [{"target": t, "tool": "test.lookup", "tier": "READ", "describes": "", "const_args": {}, "slots": {}} for t in tgts]
a = synth.upsert({**base, "intent": "check prs", "intent_key": "k-a", "name": "a", "steps": mk(["github:pull_request:list"])})
b = synth.upsert({**base, "intent": "check prs and inspect", "intent_key": "k-b", "name": "b",
                  "steps": mk(["github:pull_request:list", "github:pull_request:inspect"])})
g = graph.rebuild()
edges = pm.rows("select * from pm_edges where rel = 'shares_prefix'")
check("L3: shared prefix becomes an edge", any(e["src"] == a["procedure_id"] and e["dst"] == b["procedure_id"] for e in edges))
check("L3: shared steps become a reusable sub-skill", g["subskills"] >= 1 and pm.rows(
    "select * from pm_subskills where targets_json = ?", (json.dumps(["github:pull_request:list"]),)))
chain = graph.chain_plan("check prs and then what is the cafeteria menu",
                         lambda part: recall.cascade(scrub.intent_template(part, {})))
check("L3: compound request chained, uncovered part named as a gap",
      chain["parts"][0]["procedure_id"] == a["procedure_id"] and chain["gaps"] and "cafeteria" in chain["gaps"][0]["part"])

# ---------------------------------------------------------------- consent + governance
n_traces = len(pm.rows("select trace_id from pm_traces"))
pm.set_mode("read_only", PR.audit_id)
m5, _ = run_once("Any messages about thermal?", [S("test.lookup", {"days": 7, "topic": ["thermal"]}, "plan")])
check("consent: read-only replays but learns nothing", m5["replayed"] and len(pm.rows("select trace_id from pm_traces")) == n_traces)
pm.set_mode("off", PR.audit_id)
m6, _ = run_once("Any messages about thermal?", [S("test.lookup", {"days": 7, "topic": ["thermal"]}, "plan")])
check("consent: off -> no recall at all", m6["stage"] == "disabled" and not m6["replayed"])
try:
    pm.set_mode("everything", PR.audit_id)
    bad = False
except ValueError:
    bad = True
check("consent: unknown mode refused (stays as set)", bad and pm.get_mode() == "off")
with store.get_db() as c:
    audits = c.execute("select count(*) from audit_ledger where action = 'recall'").fetchone()[0]
recalls = len(pm.rows("select recall_id from pm_recalls"))
check("audit: one hash-chained audit line per recall", audits == recalls and recalls >= 6)
with pm.conn() as c:
    c.execute("update pm_procedures set expires_at = '2000-01-01 00:00:00' where procedure_id = ?", (a["procedure_id"],))
    c.commit()
check("governance: expired procedures retire and are never recalled",
      synth.retire_expired() >= 1 and recall.cascade(scrub.intent_template("check prs", {})) is None)
rep = ops.savings_report()
check("telemetry: savings report counts helped and not-helped recalls", rep["replayed"] >= 2 and rep["not_helped"] >= 1)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
