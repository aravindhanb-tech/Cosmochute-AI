"""The local ML layer and the per-app agent crews, with generative models disabled (COSMO_LLM_MODE=deterministic).

  router     operational phrasings the rules don't know reach their workflow; documents and small talk never do;
             the same question always gets the same route; unsure -> no route
  entities   ids from exact patterns; names without verbs; Teams <at> mentions; file names
  identity   one clear match, ambiguity never guessed, cross-app linking (GitLab username = M365 = WayPoint)
  rerank     the passage that answers first; citations keep their numbers
  risk       Isolation Forest flags a long, failing run against the project's own history; too little history -> no score
  crews      a Teams thread naming REQ-101 and !42 is linked to WayPoint and GitLab through the gate; the sender is
             matched to the MR author; the documents crew reorders and records itself; crews traced in OTel
  status     /api/ml/status says what each piece runs on and that no generative model touches tools

Run: python eval/test_ml_crews.py"""

import dataclasses
import datetime as dt
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="mlc-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "mlc", "COSMO_MEMORY_MODE": "off", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_LLM_MODE": "deterministic", "MICROSOFT_ALLOWED_ACCOUNTS": "lead@example.test", "GITHUB_TOKEN": "",
                   "GITLAB_TOKEN": "", "AURORA_PG_DSN": "", "COSMO_CHECKPOINT_DSN": "", "COSMO_KERNEL": "on",
                   "COSMO_EMBED_ONNX_DIR": "", "COSMO_RERANK_ONNX_DIR": "", "COSMO_GLINER_MODEL": "", "COSMO_SPACY_MODEL": "",
                   "COSMO_TRACING": "on", "OTEL_EXPORTER_OTLP_ENDPOINT": "", "COSMO_TRACE_DIR": str(TMP / "traces"),
                   "LOCAL_MODEL_ENDPOINT": "", "COSMO_MODEL_ENDPOINT": "", "BEDROCK_MODEL_ID": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "mlc.db"

from backend.aios import agent, capabilities, crews, gate, identity, ml, router  # noqa: E402
from backend.aios import observability as obs  # noqa: E402
from backend.aios.ml import entities as E, intent, rerank, risk  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


# ---------------------------------------------------------------- router
OPS = {"do I have any calls later today": "calendar.meetings", "what needs my sign-off": "approvals.pending",
       "what did I miss while I was out": "notifications.check", "give me a rundown of my day": "brief.daily_ops",
       "the tests are red on main, why": "ops.ci_triage"}
got = {q: [s.tool for s in agent.semantic_steps(q)] for q in OPS}
check("router: operational phrasings reach their deterministic workflow", all(got[q] == [t] for q, t in OPS.items()))
check("router: document and small-talk questions get no operational route",
      not agent.semantic_steps("could you please explain the nasa system engineering?")
      and not agent.semantic_steps("summarize the verification plan document") and not agent.semantic_steps("hi there"))
check("router: never document search for a calendar phrasing",
      not any(s.tool.startswith(("sharepoint.", "index.")) for s in agent.plan("do I have any calls later today")[0]))
check("router: unsure -> no route", intent.operational("who is luis ocla?") is None and intent.operational("lander budget") is None)
check("router: same question, same route (deterministic)",
      len({(r.name, r.score) for r in (intent.route("anything waiting on me to approve") for _ in range(3))}) == 1)
check("router: a short follow-up stays on the route the conversation is on",
      intent.follow_route("and tomorrow?", "calendar").name == "calendar")

# ---------------------------------------------------------------- entities and identity
ents = E.extract("Avery Example said REQ-101 is blocked by !42; pipeline 7781 failed. See Thermal Spec.pdf. Ping Jordan One.",
                 '<p><at id="0">Riley Example</at> can you check</p>')
kinds = {(e.kind, e.text) for e in ents}
check("entities: ids, mention, file and names (no verbs, no file words as names)",
      {("requirement", "REQ-101"), ("merge_request", "42"), ("pipeline", "7781"), ("file", "Thermal Spec.pdf"),
       ("mention", "Riley Example"), ("person", "Avery Example"), ("person", "Jordan One")} <= kinds
      and not any(k == "person" and ("Spec" in t or t.startswith("Ping")) for k, t in kinds))
C = [{"name": "Avery Example", "email": "avery.example@example.test"}, {"name": "Jordan One", "email": "j1@example.test"},
     {"name": "Jordan Two", "email": "j2@example.test"}]
check("identity: initials and email forms match one person", E.resolve("A. Example", C).status == "match"
      and E.resolve("avery.example", C).best["name"] == "Avery Example")
check("identity: a first name shared by two people is ambiguous, never guessed",
      E.resolve("Jordan", C).status == "ambiguous" and E.resolve("Jordan", C).best is None)
check("identity: nobody similar -> none", E.resolve("Luis Ocla", C).status == "none")
L = E.link({"gitlab": [{"name": "avery.example", "username": "avery.example"}],
            "m365": [{"name": "Avery Example", "email": "avery.example@example.test"}], "waypoint": [{"name": "Example, Avery"}],
            "teams": [{"name": "Jordan One"}]})
check("identity: one person across GitLab, Microsoft 365 and WayPoint; others stay apart",
      len(L) == 2 and any(set(g["apps"]) == {"gitlab", "m365", "waypoint"} for g in L))

# ---------------------------------------------------------------- rerank
ps = ["Quality performance at least-cost can be realized through the systems engineering process.",
      "The systems engineering process has three phases: concept, definition and design.",
      "Table 4 lists the radiator margins."]
order = rerank.rerank("what are the phases of the systems engineering process", ps)
check("rerank: the passage that answers comes first; the unrelated one last", order[0][0] == 1 and order[-1][0] == 2)

# ---------------------------------------------------------------- risk
base = dt.datetime(2026, 12, 1, 9)
hist = [{"id": i, "status": "success", "created_at": (base + dt.timedelta(hours=6 * i)).isoformat() + "Z",
         "updated_at": (base + dt.timedelta(hours=6 * i, minutes=8 + i % 3)).isoformat() + "Z"} for i in range(20)]
cur = {"id": 99, "status": "failed", "created_at": (base + dt.timedelta(days=6)).isoformat() + "Z",
       "updated_at": (base + dt.timedelta(days=6, minutes=41)).isoformat() + "Z"}
rk = risk.ci_risk(hist, cur)
check("risk: Isolation Forest flags a 41-minute failing run against ~9-minute passing history",
      rk["scored"] and rk["level"] in ("medium", "high") and any("longer than usual" in u for u in rk["unusual"]))
check("risk: same inputs, same score", risk.ci_risk(hist, cur)["score"] == rk["score"])
check("risk: too little history -> no score, said plainly", not risk.ci_risk(hist[:3], cur)["scored"])
check("risk: WayPoint milestone risk from blocked items", risk.milestone_risk(
    [{"req_id": "REQ-1", "status": "Blocked"}, {"req_id": "REQ-2", "status": "Done"}])["blocked"] == ["REQ-1"])

# ---------------------------------------------------------------- crews, end to end through the gate
ACTOR = "lead"
PR = identity.principal_from_claims(ACTOR, oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="lead@example.test",
                                    groups=[], profile={})
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = identity.resolve_principal
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                        "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
capabilities._microsoft = lambda a: {"teams.messages", "teams.mentions", "calendar.meetings", "people.find", "sharepoint.ask"}
capabilities._github = lambda: set()
capabilities._gitlab = lambda: {"gitlab.list_mrs"}
capabilities._waypoint = lambda: {"waypoint.requirement"}
capabilities._CACHE.clear()
CALLS = []


def stub(tool, fn):
    def h(ctx, a):
        CALLS.append((tool, dict(a)))
        return fn(ctx, a)
    gate.REGISTRY[tool] = dataclasses.replace(gate.REGISTRY[tool], handler=h)


NOW = dt.datetime.now(dt.timezone.utc).isoformat()
stub("teams.messages", lambda c, a: {"messages": [
    {"from": "Avery Example", "snippet": "REQ-101 radiator margin is short, I pushed a fix in !42", "when": NOW, "where": "Thermal chat"},
    {"from": "Riley Example", "snippet": "Thanks, will review after lunch", "when": NOW, "where": "Thermal chat"}],
    "window": "last 7 days", "person": "", "place": "", "topic": []})
stub("gitlab.list_mrs", lambda c, a: {"items": [{"number": 42, "title": "Thermal model update", "state": "open", "ci": "failed",
                                                 "author": "avery.example", "html_url": "https://gitlab.example.test/p/-/merge_requests/42"}]})
stub("waypoint.requirement", lambda c, a: {"req_id": a["req_id"], "requirement": {"req_id": a["req_id"], "title": "Radiator sizing",
                                                                                    "status": "In review"}})
mem = obs.memory()
mem.clear()
res = router.handle({"user": ACTOR, "message": "who messaged me on teams?", "tool_scope": "all", "session_id": uuid.uuid4().hex},
                    lambda r: r, lambda b: {"answer": "legacy", "sources": []})
ans = res.get("answer") or ""
crew = (res.get("agent_trace") or {}).get("crew") or []
check("teams crew: REQ-101 linked from WayPoint and !42 from GitLab, through the gate",
      ("waypoint.requirement", {"req_id": "REQ-101"}) in CALLS and any(t == "gitlab.list_mrs" for t, _ in CALLS)
      and "**REQ-101** Radiator sizing (In review)" in ans and "!42 Thermal model update" in ans)
check("teams crew: the sender is matched to the GitLab author (avery.example)", "Avery Example also wrote [!42" in ans)
check("teams crew: every agent recorded its work", {c["agent"] for c in crew if c["crew"] == "teams"}
      >= {"Reader", "Entity extractor", "Identity resolver", "Linker"})
check("teams crew: no Sources for Teams data", not res.get("sources"))
check("teams crew: traced as an agent span in the same trace as the turn",
      any(obs.to_dict(s)["name"] == "crew.teams" for s in mem.spans))

CALLS.clear()
stub("teams.messages", lambda c, a: {"messages": [{"from": "Riley Example", "snippet": "lunch at 1?", "when": NOW, "where": "Chat"}],
                                     "window": "last 7 days", "person": "", "place": "", "topic": []})
res2 = router.handle({"user": ACTOR, "message": "who messaged me on teams?", "tool_scope": "all", "session_id": uuid.uuid4().hex},
                     lambda r: r, lambda b: {"answer": "legacy", "sources": []})
check("teams crew: small talk links nothing and makes no extra reads", {t for t, _ in CALLS} == {"teams.messages"}
      and "Linked from" not in (res2.get("answer") or ""))

comp = agent.Composer(q="explain the phases of the systems engineering process")
comp.sp_ask({"status": "answered", "document": {"name": "Handbook.pdf", "web_url": "", "cite": "m365:a:b"}, "focus": ["phases"],
             "points": [{"n": 1, "text": ps[0]}, {"n": 2, "text": ps[1]}, {"n": 3, "text": ps[2]}]})
w = comp.render()
check("documents crew: reranked passage first, citation numbers kept", w.index("- The systems engineering process has three") < w.index("[1]")
      and "three phases: concept, definition and design. [2]" in w)
check("documents crew: Retriever, Citation checker, Reranker and Explainer recorded",
      {c["agent"] for c in comp.crew_log} >= {"Retriever", "Citation checker", "Reranker", "Explainer"})

# ---------------------------------------------------------------- status
st = ml.status()
check("status: every piece named, ONNX Runtime present, no generative model in tools",
      st["onnxruntime"] and st["identity_resolution"] == "RapidFuzz" and "Isolation Forest" in st["risk"]
      and st["generative_model_in_tools"] is False)
check("status: crews published for every app", set(crews.CREWS) == {"documents", "teams", "calendar", "gitlab", "prep"})

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
