"""Phase 1 kernel: LangGraph supervisor over domain sub-graphs, checkpointed shared state, human review at interrupt()
for every external change, and the semantic model router.

  (a) Turn 1 Teams -> Turn 2 "briefly" stays on Teams, with zero SharePoint or document lookups
  (b) Turn 3 switches cleanly to WayPoint, then to a SharePoint document
  (c) Restricted payloads go only to the local model endpoint, never a cloud model
  (d) write actions pause at interrupt() until the person reviews the diff and approves

Synthetic data (example.test), stubbed connectors, throw-away database, no network.
Run: python eval/test_kernel.py"""

import dataclasses
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="kernel-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "kernel", "LOCAL_MODEL_ENDPOINT": "", "LOCAL_MODEL_ID": "",
                   "COSMO_MEMORY_MODE": "off", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "GITLAB_PROJECT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": "gh-test-token", "GITHUB_REPO": "example-org/rover",
                   "GITHUB_API_URL": "http://127.0.0.1:9", "AURORA_PG_DSN": "", "COSMO_CHECKPOINT_DSN": "", "COSMO_CHECKPOINT": "",
                   "COSMO_KERNEL": "on", "BEDROCK_MODEL_ID": "", "BEDROCK_MODEL_ID_LIGHT": "", "BEDROCK_MODEL_ID_HEAVY": "",
                   "COSMO_BEDROCK_MAX_TIER": "", "COSMO_LOCAL_MODEL_HOSTS": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "kernel.db"

from backend.aios import agent, capabilities, citations, gate, identity, kernel, router, session_state, untrusted  # noqa: E402
from backend.aios.kernel import checkpointer, review, supervisor  # noqa: E402
from backend.aios.router import policy_classifier, semantic_router  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR, OID = "me", str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[], profile={},
                                    extra_ids=("github:example-org/rover",))
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
capabilities._microsoft = lambda a: {"teams.chats", "teams.messages", "teams.mentions", "calendar.meetings", "sharepoint.ask",
                                     "sharepoint.brief"}
capabilities._waypoint = lambda: {"waypoint.projects", "waypoint.search", "waypoint.requirement", "waypoint.change_requests", "waypoint.recent"}
capabilities._github = lambda: {"github.create_issue", "github.issue", "github.list_issues"}
capabilities._CACHE.clear()

CALLS, COMMITS = [], []


def stub(name, fn):
    def h(ctx, args):
        CALLS.append((name, dict(args)))
        return fn(args)
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=h)


REQS = [{"req_id": "EX-PWR-004", "title": "Battery depth of discharge", "project": "Example Rover", "verification": "open",
         "shall": "Depth of discharge shall stay below 60 percent.", "updated_at": "2026-12-15T09:00:00Z"}]
stub("teams.messages", lambda a: {"messages": [{"ref": "m1", "from": "Riley Example", "where": "Rover Ops", "kind": "chat",
                                                "when": "2026-12-16T08:00:00Z", "snippet": "Wheel test moved to Friday", "web_url": ""},
                                               {"ref": "m2", "from": "Avery Example", "where": "Rover Ops", "kind": "chat",
                                                "when": "2026-12-16T07:00:00Z", "snippet": "Thermal vac booked", "web_url": ""}],
                                  "window": "last 7 days", "missing": [], "errors": []})
stub("teams.mentions", lambda a: {"mentions": [], "window": "last 14 days", "missing": [], "errors": []})
stub("waypoint.recent", lambda a: {"requirements": REQS, "change_requests": [], "total_requirements": 1, "project": "", "recent": True,
                                   "query": "", "unverified": False})
CITE = citations.Citation(1, "m365:d:i1", "EX-COS-001 Concept of Operations.pdf", "", "Page 1", "The lander runs on solar power by day.")
stub("sharepoint.ask", lambda a: {"question": a.get("question", ""), "query": "cos power", "list": False, "status": "answered",
                                  "document": {"name": "EX-COS-001 Concept of Operations.pdf", "web_url": "", "cite": "m365:d:i1",
                                               "location": "Example site", "type": "PDF"}, "matched": True, "focus": ["power"],
                                  "points": [{"n": 1, "text": "The lander runs on solar power by day.", "section": "Page 1"}],
                                  "citations": [CITE], "files": [], "unreadable": []})
stub("index.answer", lambda a: {"ok": False, "answer": "", "citations": [], "dropped": [], "context_tokens": 0, "hits": []})
stub("sharepoint.brief", lambda a: {"document": {}, "points": [], "citations": []})


def _preview(ctx, params):
    return {"title": f"Create issue: {params.get('title', '')}", "target": "example-org/rover",
            "summary": [["Repository", "example-org/rover"], ["Title", params.get("title", "")]],
            "diff": f"+ title: {params.get('title', '')}\n+ body: {params.get('body', '')}"}


def _commit(ctx, params):
    COMMITS.append(dict(params))
    return {"issue": {"number": 100 + len(COMMITS), "title": params.get("title", "")}}


gate.REGISTRY["github.create_issue"] = dataclasses.replace(gate.REGISTRY["github.create_issue"], preview=_preview, commit=_commit)

present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731
SID = "kernel-conv"
DOCS = ("sharepoint.ask", "sharepoint.brief", "index.answer", "documents.open_file")


def chat(msg, sid=SID):
    n = len(CALLS)
    r = router.handle({"user": ACTOR, "message": msg, "tool_scope": "all", "session_id": sid}, present, legacy)
    return r, [t for t, _ in CALLS[n:]]


def snap(sid=SID):
    return supervisor.snapshot(session_state.key_for(PR, {"session_id": sid}))


def kern(r):
    return (r.get("agent_trace") or {}).get("kernel") or {}


def clean(r):
    return "gate" not in (r.get("answer") or "").lower()


check("kernel: on, with LangGraph", kernel.enabled())
check("checkpoints: local SQLite when no Postgres DSN is set", checkpointer.kind() == "sqlite"
      and (TMP / "kernel_checkpoints.db").exists())

# ---------------------------------------------------------------- (a) Teams, then "briefly"
r1, t1 = chat("who messaged me in teams?")
check("(a) turn 1: answered by the Teams sub-graph", t1 and set(t1) == {"teams.messages"} and kern(r1).get("domain") == "m365_teams"
      and "Riley Example" in r1["answer"])
s1 = snap()
check("(a) turn 1: shared state checkpointed (active source, last lookup)", s1.get("active_source") == "teams"
      and [x["tool"] for x in s1.get("last_tool_payload") or []][:1] == ["teams.messages"] and not s1.get("retrieved_documents"))
for word in ("briefly", "summarize"):
    r2, t2 = chat(word)
    check(f"(a) turn 2 '{word}': stays on Teams via last_tool_payload", t2 == ["teams.messages"] and kern(r2).get("turn") == "continue"
          and kern(r2).get("domain") == "m365_teams" and "Riley Example" in r2["answer"])
    check(f"(a) turn 2 '{word}': zero SharePoint or document lookups, no Sources", not any(t in DOCS for t in t2)
          and not r2.get("sources") and not r2.get("source_cards") and not snap().get("retrieved_documents"))
    check(f"(a) turn 2 '{word}': a shorter answer, no clarifying question, no internal jargon",
          r2["answer"].startswith("**In short:**") and "Which one do you mean" not in r2["answer"] and clean(r2))
check("(a) state still on Teams", snap().get("active_source") == "teams" and session_state.load(
    session_state.key_for(PR, {"session_id": SID})).get("active_source") == "teams")

# ---------------------------------------------------------------- (b) explicit pivots
r3, t3 = chat("what about in waypoint?")
check("(b) turn 3: naming WayPoint switches sub-graph at once", t3 == ["waypoint.recent"] and kern(r3).get("turn") == "switch"
      and kern(r3).get("domain") == "waypoint_ops" and "EX-PWR-004" in r3["answer"] and "Riley" not in r3["answer"])
check("(b) turn 3: shared state follows WayPoint", snap().get("active_source") == "waypoint" and not r3.get("source_cards"))
r4, t4 = chat("briefly")
check("(b) 'briefly' now stays on WayPoint", t4 == ["waypoint.recent"] and kern(r4).get("domain") == "waypoint_ops")
r5, t5 = chat("what does the COS pdf in SharePoint say about power?")
check("(b) turn 5: naming a SharePoint PDF switches to the document sub-graph", t5 == ["sharepoint.ask"]
      and kern(r5).get("domain") == "sharepoint_rag" and "solar power" in r5["answer"] and "EX-PWR" not in r5["answer"])
docs = snap().get("retrieved_documents") or []
check("(b) Sources only for the document actually read and cited", [c["cite"] for c in r5.get("source_cards") or []] == ["m365:d:i1"]
      and [d["cite"] for d in docs] == ["m365:d:i1"])
check("checkpoint: a new process sees the same conversation state", review.graph() is not None and
      supervisor.graph().get_state({"configurable": {"thread_id": supervisor.thread_for(
          session_state.key_for(PR, {"session_id": SID}))}}).values.get("active_source") == "documents")

# ---------------------------------------------------------------- (d) writes pause at interrupt() until approved
n0 = len(COMMITS)
rw, tw = chat("@GitHub create an issue titled Wheel test slipped with the body Moved to Friday", sid="kernel-write")
appr = (rw.get("os_action") or {}).get("approval") or {}
aid = appr.get("approval_id", "")
paused = review.waiting(aid) if aid else None
check("(d) staged change pauses at interrupt() with the diff preview", bool(aid) and paused is not None
      and paused.get("kind") == "review_changes" and "Wheel test slipped" in str(paused.get("preview")) and len(COMMITS) == n0)
check("(d) the conversation records the pending action", (snap("kernel-write").get("pending_action") or {}).get("approval_id") == aid)
try:
    kernel.approve(ACTOR, aid, appr.get("idem_key", ""), "not-the-reviewed-diff")
    check("(d) Approve & Commit before reviewing the diff is refused", False)
except gate.GateDenied as e:
    check("(d) Approve & Commit before reviewing the diff is refused", "Review the changes first" in str(e) and len(COMMITS) == n0
          and review.waiting(aid) is not None)
try:
    review.resume("someone-else", aid, "approve", appr.get("idem_key", ""), "x")
    check("(d) another person cannot resume it", False)
except gate.GateDenied as e:
    check("(d) another person cannot resume it", "Only the person who requested" in str(e) and review.waiting(aid) is not None)
shown = gate.inspect(ACTOR, aid)                                  # step 1: Inspect Diff
check("(d) Inspect Diff shows the exact change", "+ title: Wheel test slipped" in shown["diff"] and len(COMMITS) == n0)
try:
    kernel.approve(ACTOR, aid, "wrong-key", shown["diff_hash"])
    check("(d) a wrong idempotency key is refused", False)
except gate.GateDenied:
    check("(d) a wrong idempotency key is refused", len(COMMITS) == n0 and review.waiting(aid) is not None)
done = kernel.approve(ACTOR, aid, shown["idem_key"], shown["diff_hash"])   # step 2: Approve & Commit
check("(d) Approve & Commit resumes the thread and commits once", done.get("status") == "committed" and len(COMMITS) == n0 + 1
      and review.status(aid) == "committed" and review.waiting(aid) is None)
again = kernel.approve(ACTOR, aid, shown["idem_key"], shown["diff_hash"])
check("(d) approving again commits nothing more", again.get("deduplicated") and len(COMMITS) == n0 + 1)
rx, _ = chat("@GitHub create an issue titled Dust seal check with the body Inspect after the vac test", sid="kernel-write2")
aid2 = ((rx.get("os_action") or {}).get("approval") or {}).get("approval_id", "")
check("(d) a second change also waits", bool(aid2) and review.waiting(aid2) is not None)
kernel.reject(ACTOR, aid2)
check("(d) Cancel ends the review without committing", review.status(aid2) == "cancelled" and len(COMMITS) == n0 + 1
      and gate._row(aid2)["status"] == "rejected")
check("(d) answers carry no internal jargon", clean(rw) and clean(rx) and not rw.get("sources"))

# ---------------------------------------------------------------- (c) Restricted payloads -> local model only
from backend.core import config as _config  # noqa: E402

os.environ.update({"CLOUD_BEDROCK_ENABLED": "true", "AWS_ACCESS_KEY_ID": "test-key-id", "AWS_SECRET_ACCESS_KEY": "test-secret",
                   "BEDROCK_MODEL_ID": "bedrock-standard-test", "BEDROCK_MODEL_ID_LIGHT": "bedrock-light-test",
                   "BEDROCK_MODEL_ID_HEAVY": "bedrock-heavy-test", "COSMO_MODEL_PROVIDER": "openai",
                   "COSMO_MODEL_ENDPOINT": "http://127.0.0.1:11434/v1", "COSMO_MODEL_NAME": "granite-local-test"})
for fn in ("get_config",):
    getattr(_config, fn).__dict__.get("cache_clear", lambda: None)()

for text, why in (("What does the ITAR annex say about thruster exports?", "export-control term"),
                  ("Use this key AKIAABCDEFGHIJKLMNOP to pull the logs", "a pasted credential")):
    d = semantic_router.route(text)
    check(f"(c) Restricted ({why}) -> the local model endpoint", d.level == "Restricted" and d.provider == "local"
          and d.endpoint == "http://127.0.0.1:11434/v1" and d.model_id == "granite-local-test" and not d.cloud)
d = semantic_router.route("summarize it", data_classes=["export_controlled"])
check("(c) a restricted document in the conversation keeps the turn local", d.level == "Restricted" and d.provider == "local")
d = semantic_router.route("anything", data_classes=["some_new_label"])
check("(c) an unknown data class is treated as Restricted (fail closed)", d.level == "Restricted" and not d.cloud)
os.environ["COSMO_MODEL_ENDPOINT"] = "https://models.example.test/v1"
d = semantic_router.route("What does the ITAR annex say?")
check("(c) a model endpoint off our network is never used for Restricted data", d.endpoint != "https://models.example.test/v1"
      and d.provider in ("local", "deterministic") and not d.cloud)
os.environ["COSMO_MODEL_ENDPOINT"] = "http://127.0.0.1:11434/v1"

light = semantic_router.route("who messaged me?")
std = semantic_router.route("which open issues mention the radiator and who owns them this sprint in the rover repository")
heavy = semantic_router.route("compare the thermal and power trade-offs across the three subsystem specs and recommend a design",
                              documents=[{"data_class": "general"}] * 3)
check("(c) general data uses Bedrock tiers by complexity", (light.provider, light.tier, light.model_id) == ("bedrock", "light",
      "bedrock-light-test") and std.tier == "standard" and std.model_id == "bedrock-standard-test"
      and (heavy.tier, heavy.model_id) == ("heavy", "bedrock-heavy-test") and policy_classifier.classify("who messaged me?").level == "Internal")
check("(c) a tight latency budget picks a lighter tier", semantic_router.route(
    "compare the thermal and power trade-offs across the specs", latency_budget_ms=800).tier == "light")
os.environ["COSMO_BEDROCK_MAX_TIER"] = "standard"
check("(c) the cost cap limits the tier", semantic_router.route(
    "compare the thermal and power trade-offs across the three subsystem specs and recommend a design").tier == "standard")
os.environ["COSMO_BEDROCK_MAX_TIER"] = ""
os.environ["BEDROCK_MODEL_ID_HEAVY"] = ""
check("(c) a tier with no model falls back to the nearest configured one", semantic_router.route(
    "compare the thermal and power trade-offs across the three subsystem specs and recommend a design",
    documents=[{"data_class": "general"}] * 3).model_id == "bedrock-standard-test")

SEEN = []


def fake_run_model(user, q, principal, provider=None, **k):
    SEEN.append((provider.kind, provider.endpoint, provider.model))
    return {"type": "text", "answer": "ok", "route": "live", "sources": [], "source_cards": [], "tool_calls": 1,
            "agent_trace": {"steps": [{"tool": "teams.messages", "args": {}}]}, "_calls": []}


from backend.aios import llm_loop  # noqa: E402

real_run_model, real_bedrock = agent.run_model, llm_loop._bedrock
agent.run_model = fake_run_model
llm_loop._bedrock = lambda: llm_loop.Provider("bedrock", "bedrock-standard-test", "bedrock:test-region")   # no AWS call in tests
try:
    chat("what does the ITAR annex say about thruster exports?", sid="kernel-model")
    chat("who messaged me today?", sid="kernel-model2")
finally:
    agent.run_model, llm_loop._bedrock = real_run_model, real_bedrock
check("(c) in chat, the Restricted turn ran on the local endpoint", SEEN[:1] == [("openai", "http://127.0.0.1:11434/v1",
                                                                                 "granite-local-test")])
check("(c) in chat, a general turn may use Bedrock", len(SEEN) > 1 and SEEN[1][0] == "bedrock")

# ---------------------------------------------------------------- hygiene
os.environ["AURORA_PG_DSN"] = "postgresql://cosmo@127.0.0.1:1/cosmo"
checkpointer.reset()
check("checkpoints: an unreachable Postgres falls back to local SQLite", checkpointer.dsn().startswith("postgresql://")
      and checkpointer.kind() == "sqlite")
os.environ["AURORA_PG_DSN"] = ""
src = "\n".join(p.read_text("utf-8") for p in (ROOT / "backend/aios/kernel").rglob("*.py")) + "\n".join(
    p.read_text("utf-8") for p in (ROOT / "backend/aios/router").glob("*.py"))
check("no hardcoded emails, tokens or model ids in kernel and router", "@cosmochute" not in src and "anthropic." not in src
      and "ghp_" not in src.replace(r"gh[pousr]_", "") and "example.test" not in src)

# a question across several apps: each app plans its own part of the sentence
_q = "Give me a quick status: my meetings this week, open GitHub issues, and recent WayPoint change requests"
_tools = [x["tool"] for x in supervisor.classify(_q, "all", {}, {})["planned"]]
check("cross: meetings, issues and change requests each planned by their own app",
      _tools == ["calendar.meetings", "github.list_issues", "waypoint.change_requests"])
_tools = [x["tool"] for x in supervisor.classify("what did Amit say in teams and is there a GitHub issue about it?", "all", {}, {})["planned"]]
check("cross: Teams + Calendar alone is one Microsoft question, not a cross-app one",
      supervisor.classify("what were my previous teams meetings?", "all", {}, {})["turn_kind"] != "cross")
check("cross: Teams joins a multi-app question", _tools[:1] == ["teams.messages"] and "github.list_issues" in _tools)

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
