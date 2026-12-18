"""Cosmo Model OS loop: shared session state + follow-ups, meeting details, the model decision validator, the
inter-agent bus, mic-only voice, Microsoft read-only, GitLab connector (fake HTTP server), capabilities, live
notifications, and the training pipeline (trajectory export, OS-loop rewards, golden-gated promotion).
Everything runs on a throw-away SQLite database with synthetic example.test data; fake servers on 127.0.0.1 only.
Run: python eval/test_os_loop.py"""

import dataclasses
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="os-loop-test-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "osl-test", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "on",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_REPO": "acme/rocket", "GITHUB_TOKEN": "",
                   "COSMO_MODEL_PROVIDER": "none", "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "COSMO_STT_PROVIDER": "browser",
                   "GITLAB_TOKEN": "", "GITLAB_PROJECT": "", "CLOUD_BEDROCK_ENABLED": "false"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "osl_test.db"

from backend.aios import agent, capabilities, gate, identity, model_router, notifications, router, session_state  # noqa: E402
from backend.aios.gate import GateDenied, Tool  # noqa: E402
from backend.aios.identity import Tier  # noqa: E402
from backend.aios.procedural_memory import store as pm  # noqa: E402
from backend.aios.slm import bus, cosmo, runtime, schema, tasks  # noqa: E402
from backend.aios.training import eval_gate, export, finetune, rewards  # noqa: E402
from backend.aios.voice import adapters  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR, OID = "me", str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[], profile={})
identity.resolve_principal = lambda a: PR
gate.identity.resolve_principal = lambda a: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
COMMITS = {"n": 0}
gate.REGISTRY["test.lookup"] = Tool("test.lookup", Tier.READ, "test", "List items", handler=lambda c, a: {"items": [{"ref": "x"}]})
gate.REGISTRY["test.publish"] = Tool("test.publish", Tier.WRITE, "test", "Publish an update",
                                     preview=lambda c, a: {"title": "Publish", "diff": "x", "summary": []},
                                     commit=lambda c, a: COMMITS.__setitem__("n", COMMITS["n"] + 1) or {"done": True})
_asked = agent.user_asked_for
agent.user_asked_for = lambda tool, q: True if tool == "test.publish" else _asked(tool, q)
# This test has no Microsoft sign-in: the synthetic calendar tools stand in for what a signed-in token would allow.
capabilities._microsoft = lambda actor_id: {"calendar.meetings", "calendar.meeting_detail"}

# ---------------------------------------------------------------- synthetic calendar (no Graph)
NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _mtg(ref, subject, hours_ago, org="Avery Example"):
    s = NOW - dt.timedelta(hours=hours_ago)
    return {"ref": ref, "subject": subject, "start": s.isoformat(), "end": (s + dt.timedelta(minutes=45)).isoformat(), "tz": "UTC",
            "organizer": {"name": org, "email": "avery@example.test"}, "you_organized": False, "your_response": "accepted",
            "attendees": [{"name": "Riley Example", "email": "riley@example.test", "response": "accepted", "type": "required"},
                          {"name": "Sam Example", "email": "sam@example.test", "response": "tentative", "type": "optional"}],
            "teams_meeting": True, "online": True, "join_url": "", "web_link": "", "location": "", "cancelled": False,
            "type": "singleInstance", "provider": "teamsForBusiness"}


MEETINGS = [_mtg("aaaaaaaaaaa1", "Lander thermal review", 20), _mtg("bbbbbbbbbbb2", "Avionics sync", 26)]
DETAIL_CALLS = []


def fake_meetings(ctx, args):
    return {"window": "last 30 days", "meetings": MEETINGS, "total": len(MEETINGS), "missing": [], "query": args.get("query", "")}


def fake_detail(ctx, args):
    DETAIL_CALLS.append(dict(args))
    m = next((x for x in MEETINGS if x["ref"] == args.get("ref") or (args.get("query") and args["query"].lower() in x["subject"].lower())), None)
    return {"meeting": m, "agenda": "1. Radiator margins\n2. Heater duty cycle" if m else "", "agenda_flags": [],
            "attachments": [{"name": "thermal-model.xlsx"}] if m else [], "links": [], "chat": [], "missing": []}


for name, fn in (("calendar.meetings", fake_meetings), ("calendar.meeting_detail", fake_detail)):
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=fn)

present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(msg, sid="conv-1", **extra):
    return router.handle({"user": ACTOR, "message": msg, "tool_scope": "all", "session_id": sid, **extra}, present, legacy)


# ---------------------------------------------------------------- 1. the reported bug: follow-up after a meetings answer
r1 = chat("what were my previous teams meetings?")
check("turn 1: meetings answered live", r1["route"] == "live" and "Lander thermal review" in r1["answer"])
st = session_state.load(session_state.key_for(PR, {"session_id": "conv-1"}))
check("state: both meetings recorded with refs", {e["ref"] for e in st["entities"] if e["kind"] == "meeting"} == {"aaaaaaaaaaa1", "bbbbbbbbbbb2"})
check("state: no emails stored in session state", "@example.test" not in json.dumps(st))
r2 = chat("Explain inmo detail?")
check("follow-up 'Explain inmo detail?' stays live (not Documents)", r2["route"] == "live" and r2.get("intent") != "documents")
check("follow-up opens meeting details", DETAIL_CALLS and DETAIL_CALLS[-1].get("ref") in ("aaaaaaaaaaa1", "bbbbbbbbbbb2"))
check("follow-up answer has agenda + attendees", "Radiator margins" in r2["answer"] and "Attendees" in r2["answer"])
check("follow-up has no Sources panel for live data", not r2.get("source_cards"))
check("follow-up marked in trace", (r2.get("agent_trace") or {}).get("followup") is True)
DETAIL_CALLS.clear()
r3 = chat("explian the second one")
check("misspelled ordinal follow-up -> second meeting", DETAIL_CALLS and DETAIL_CALLS[-1]["ref"] == "bbbbbbbbbbb2" and "Avionics sync" in r3["answer"])
DETAIL_CALLS.clear()
r4 = chat("who attended the thermal one")
check("follow-up by title words -> that meeting", DETAIL_CALLS and DETAIL_CALLS[-1]["ref"] == "aaaaaaaaaaa1")
r5 = chat("Explain inmo detail?", sid="conv-other")
check("other conversation has no context -> not a follow-up", (r5.get("agent_trace") or {}).get("followup") is not True)
DETAIL_CALLS.clear()
chat("what were my previous teams meetings?", sid="draft-9")
rs = chat("Explain inmo detail?", sid="chat-saved-9", conversation_id="draft-9")
check("saved chat continues its draft's context", rs["route"] == "live" and DETAIL_CALLS)
session_state.alias(PR.audit_id, "conv-1", "chat-saved-1")
check("alias: draft context carried to the saved chat", session_state.load(session_state.key_for(PR, {"session_id": "chat-saved-1"}))["entities"])
DETAIL_CALLS.clear()
r6 = chat("brief me on the meeting Avionics sync agenda", sid="conv-3")
check("planner: 'brief me on the meeting X' -> meeting details", DETAIL_CALLS and "Avionics" in DETAIL_CALLS[-1].get("query", ""))
st = session_state.empty()
check("is_followup: new target is not a follow-up", not session_state.is_followup("open pull requests?", session_state.absorb(
    st, [("calendar.meetings", {}, fake_meetings(None, {}))], "q", "live")))
check("is_followup: no focus -> never", not session_state.is_followup("explain more", session_state.empty()))

# ---------------------------------------------------------------- 2. formatting (garbled calendar text)
check("answer lines are complete (no 'yesterday,na' / 'organizeddle')",
      all(bad not in r1["answer"] for bad in (",na", "organizeddle")) and "organised by Avery Example" in r1["answer"])

# ---------------------------------------------------------------- 3. Cosmo Model decision validation
tools = {n: t for n, t in gate.REGISTRY.items() if t.tier.value in ("READ", "DRAFT")}
ok, probs = cosmo.validate({"mode": "live", "calls": [{"tool": "calendar.meeting_detail", "args": {"ref": "aaaaaaaaaaa1"}}],
                            "reply": "", "focus_refs": ["aaaaaaaaaaa1"], "confidence": 0.9}, tools, "explain that meeting")
check("cosmo: valid decision accepted", ok is not None and not probs)
bad, probs = cosmo.validate({"mode": "live", "calls": [{"tool": "test.publish", "args": {}}], "reply": "", "focus_refs": [],
                             "confidence": 0.9}, tools, "publish it")
check("cosmo: WRITE tool rejected (never a model decision)", bad is None and probs)
bad, probs = cosmo.validate({"mode": "live", "calls": [{"tool": "mail.read_all", "args": {}}], "reply": "", "focus_refs": [],
                             "confidence": 0.9}, tools, "read mail")
check("cosmo: unknown tool rejected", bad is None)
bad, _ = cosmo.validate({"mode": "live", "calls": [{"tool": "calendar.meetings", "args": {"evil": 1}}], "reply": "", "focus_refs": [],
                         "confidence": 0.9}, tools, "meetings")
check("cosmo: unexpected argument rejected", bad is None)
bad, _ = cosmo.validate({"mode": "chat", "calls": [{"tool": "teams.mentions", "args": {}}], "reply": "hi", "focus_refs": [],
                         "confidence": 0.9}, tools, "Hi")
check("cosmo: chat mode with tools rejected", bad is None)
bad, _ = cosmo.validate({"mode": "rag", "calls": [{"tool": "teams.mentions", "args": {}}], "reply": "", "focus_refs": [],
                         "confidence": 0.9}, tools, "what does the spec say")
check("cosmo: RAG mode only uses document tools", bad is None)
bad, _ = cosmo.validate({"mode": "live", "calls": [{"tool": "github.draft_fix_pr", "args": {"edits": []}}], "reply": "", "focus_refs": [],
                         "confidence": 0.9}, tools, "what's failing")
check("cosmo: DRAFT only when the user asked for it", bad is None)
check("cosmo: no decision when no model is configured", cosmo.decide("x", {}, "", PR) is None)
check("cosmo: system prompt lists READ/DRAFT tools, never WRITE",
      "calendar.meeting_detail" in cosmo.system_prompt() and "github.merge_pr" not in cosmo.system_prompt()
      and "gitlab.merge_mr" not in cosmo.system_prompt())
check("route_task: no grammar task", "grammar" not in model_router.SLM_TASKS)
check("route_task: restricted never escalates to Bedrock", model_router.route_task("routing", "restricted", 0.1).provider != "bedrock")
check("tasks: deterministic route greets with zero tools", tasks.deterministic_route("Hi", "all")["calls"] == [])

# ---------------------------------------------------------------- 4. model in the loop (fake OpenAI-compatible endpoint)
MODE = {"decision": "good"}


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        system, user = body["messages"][0]["content"], body["messages"][1]["content"]
        if system.startswith("Answer only from the passages"):
            out = "Eight M6 fasteners [1]."
        else:
            u = json.loads(user)
            focus = (u.get("session_state") or {}).get("focus") or []
            if MODE["decision"] == "write":
                out = {"mode": "live", "calls": [{"tool": "test.publish", "args": {}}], "reply": "", "focus_refs": [], "confidence": 0.99}
            elif MODE["decision"] == "greet_tools":
                out = {"mode": "live", "calls": [{"tool": "teams.mentions", "args": {}}], "reply": "", "focus_refs": [], "confidence": 0.99}
            elif focus:
                out = {"mode": "live", "calls": [{"tool": "calendar.meeting_detail", "args": {"ref": focus[0]["ref"]}}], "reply": "",
                       "focus_refs": [focus[0]["ref"]], "confidence": 0.95}
            elif rewards.is_greeting(u.get("request", "")):
                out = {"mode": "chat", "calls": [], "reply": "Hi!", "focus_refs": [], "confidence": 0.99}
            else:
                out = {"mode": "live", "calls": [{"tool": "calendar.meetings", "args": {"when": "past"}}], "reply": "", "focus_refs": [],
                       "confidence": 0.9}
            out = json.dumps(out)
        data = json.dumps({"choices": [{"message": {"content": out}}]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(data)


srv = HTTPServer(("127.0.0.1", 0), FakeModel)
threading.Thread(target=srv.serve_forever, daemon=True).start()
MODEL_URL = f"http://127.0.0.1:{srv.server_address[1]}/v1"


def model_on():
    os.environ.update({"COSMO_MODEL_PROVIDER": "vllm", "COSMO_MODEL_ENDPOINT": MODEL_URL, "COSMO_MODEL_NAME": "cosmo-model-test"})


def model_off():
    os.environ.update({"COSMO_MODEL_PROVIDER": "none", "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": ""})


model_on()
check("runtime: COSMO_MODEL_* configures the endpoint", runtime.available() and runtime.config()["endpoint"] == MODEL_URL)
chat("what were my previous teams meetings?", sid="conv-m")
DETAIL_CALLS.clear()
rm = chat("tell me more about it", sid="conv-m")
check("follow-up: decided from the session state, not a model (the Cosmo model is retired, even when configured)",
      (rm.get("agent_trace") or {}).get("planner") == "session context" and DETAIL_CALLS)
MODE["decision"] = "write"
DETAIL_CALLS.clear()
rw = chat("tell me more about it", sid="conv-m")
check("model loop: model choosing a WRITE is rejected, falls back safely",
      COMMITS["n"] == 0 and (rw.get("agent_trace") or {}).get("planner") != "cosmo model" and DETAIL_CALLS)
MODE["decision"] = "greet_tools"
rg = chat("Hi", sid="conv-g")
check("model loop: greeting never gets tools", rg["route"] == "conversation")
MODE["decision"] = "good"
model_off()

# ---------------------------------------------------------------- 5. bus, approvals, voice, Microsoft read-only
env = bus.new_envelope("gitlab.list_mrs", {}, tier="READ")
check("bus: GitLab handled by the Git specialist", env["to_agent"] == "git_fixer" and bus.check(env) == [])
env = bus.new_envelope("calendar.meeting_detail", {"ref": "aaaaaaaaaaa1"}, tier="READ")
check("bus: meeting detail -> calendar specialist", env["to_agent"] == "teams_calendar")
rep = bus.dispatch(ACTOR, PR, bus.new_envelope("test.publish", {"text": "x"}, tier="WRITE"), "publish the update")
check("bus: WRITE only stages a review card", rep["status"] == "staged" and COMMITS["n"] == 0)

from backend import server  # noqa: E402

for path in ("/api/aios/approvals/approve", "/api/aios/approvals/inspect"):
    try:
        server.ROUTES_POST[path]({"user": ACTOR, "approval_id": "a1", "idem_key": "k", "diff_hash": "h", "input_mode": "voice"})
        check(f"approval: {path.rsplit('/', 1)[1]} refused without the card", False)
    except GateDenied:
        check(f"approval: {path.rsplit('/', 1)[1]} refused without the card", True)
check("voice: speaker/TTS and grammar routes removed", not any(p in server.ROUTES_POST for p in
      ("/api/aios/voice/speak", "/api/aios/correct", "/api/aios/correct/feedback")))
check("voice: transcription route kept (mic)", "/api/aios/voice/transcribe" in server.ROUTES_POST)
check("voice: STT config only, browser by default", adapters.config() == {"stt": "browser"} and not hasattr(adapters, "synthesize"))
rv = router.handle({"user": ACTOR, "message": "Hi", "tool_scope": "all", "input_mode": "voice", "voice_reply": True}, present, legacy)
check("voice: spoken request runs the loop, no speech returned", rv.get("input_mode") == "voice" and "speech" not in rv)
for t in ("teams.post_channel_update", "sharepoint.publish_revision", "teams.prepare_card"):
    check(f"microsoft read-only: {t} not registered", t not in gate.REGISTRY)
_ms_writes = [t for t in gate.REGISTRY.values() if t.source in ("calendar", "teams", "sharepoint", "m365", "microsoft")
             and t.tier.value != "READ"]
check("microsoft: every non-READ Microsoft tool is an approval-gated WRITE (book a meeting, send a Teams message, upload & share)",
      {t.name for t in _ms_writes} == {"calendar.book_meeting", "teams.send_message", "sharepoint.upload_share"}
      and all(t.tier.value == "WRITE" and t.preview and t.commit and not t.handler for t in _ms_writes)
      and gate.REGISTRY["calendar.book_meeting"].tier.value == "WRITE")
check("microsoft read-only: no Teams post route", "/api/teams/post" not in server.ROUTES_POST)
rp = chat("post to the general teams channel", sid="conv-p")
check("microsoft read-only: posting request explained, nothing staged", "read-only" in rp["answer"] and not rp.get("os_action"))

# ---------------------------------------------------------------- 6. GitLab connector (fake GitLab API)
GL = {"merged": 0, "branches": [], "commits": [], "mrs_created": []}


class FakeGitLab(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("PRIVATE-TOKEN") != "glpat-test-token-000000":
            return self._send(401, {"message": "401 Unauthorized"})
        p = urlparse(self.path).path
        mr = {"iid": 7, "title": "Fix heater loop for REQ-101", "description": "Implements REQ-101", "state": "opened", "draft": False,
              "source_branch": "fix/heater", "target_branch": "main", "sha": "abc123def4567890", "web_url": "https://gitlab.example.test/acme/rocket/-/merge_requests/7",
              "author": {"username": "riley"}, "reviewers": [{"username": "tester"}], "assignees": [], "updated_at": NOW.isoformat(),
              "head_pipeline": {"status": "failed"}}
        if p.endswith("/projects/acme%2Frocket"):
            return self._send(200, {"id": 1, "path_with_namespace": "acme/rocket", "default_branch": "main",
                                    "permissions": {"project_access": {"access_level": 30}, "group_access": None}})
        if p.endswith("/user"):
            return self._send(200, {"username": "tester", "id": 5})
        if p.endswith("/merge_requests"):
            return self._send(200, [mr])
        if p.endswith("/merge_requests/7"):
            return self._send(200, mr)
        if p.endswith("/merge_requests/7/changes"):
            return self._send(200, {**mr, "changes": [{"new_path": "fw/heater.c", "old_path": "fw/heater.c", "new_file": False,
                                                       "deleted_file": False, "renamed_file": False, "diff": "@@ -1 +1 @@\n-a\n+b\n"}]})
        if p.endswith("/merge_requests/7/pipelines"):
            return self._send(200, [{"id": 900, "status": "failed", "ref": "fix/heater", "sha": "abc123def4567890",
                                     "web_url": "https://gitlab.example.test/p/900", "updated_at": NOW.isoformat()}])
        if p.endswith("/pipelines"):
            return self._send(200, [{"id": 900, "status": "failed", "ref": "fix/heater", "sha": "abc", "web_url": "https://gitlab.example.test/p/900",
                                     "updated_at": NOW.isoformat()}])
        if p.endswith("/issues"):
            return self._send(200, [{"iid": 3, "title": "Heater overshoot", "description": "See REQ-101", "state": "opened",
                                     "web_url": "https://gitlab.example.test/i/3", "author": {"username": "sam"}, "assignees": [],
                                     "labels": [], "updated_at": NOW.isoformat()}])
        return self._send(404, {"message": "404 Not Found"})

    def do_POST(self):
        p = urlparse(self.path).path
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        if p.endswith("/repository/branches"):
            from urllib.parse import parse_qs

            name = body.get("branch") or parse_qs(urlparse(self.path).query).get("branch", [""])[0]
            GL["branches"].append(name)
            return self._send(201, {"name": name})
        if p.endswith("/repository/commits"):
            GL["commits"].append(body)
            return self._send(201, {"id": "c0ffee0000000000"})
        if p.endswith("/merge_requests"):
            GL["mrs_created"].append(body)
            return self._send(201, {"iid": 8, "web_url": "https://gitlab.example.test/acme/rocket/-/merge_requests/8",
                                    "source_branch": body.get("source_branch"), "target_branch": body.get("target_branch"), "title": body.get("title")})
        return self._send(404, {})

    def do_PUT(self):
        if urlparse(self.path).path.endswith("/merge_requests/7/merge"):
            GL["merged"] += 1
            return self._send(200, {"state": "merged", "merge_commit_sha": "feed0000"})
        return self._send(404, {})


gsrv = HTTPServer(("127.0.0.1", 0), FakeGitLab)
threading.Thread(target=gsrv.serve_forever, daemon=True).start()
os.environ.update({"GITLAB_URL": f"http://127.0.0.1:{gsrv.server_address[1]}", "GITLAB_TOKEN": "glpat-test-token-000000",
                   "GITLAB_PROJECT": "acme/rocket", "GITLAB_WEBHOOK_SECRET": "whsec-test"})
from backend.connectors import gitlab_client  # noqa: E402

gitlab_client.invalidate()
capabilities.clear()
check("gitlab: configured from env only", gitlab_client.configured() and gitlab_client.project() == "acme/rocket")
check("gitlab: access level read from the token (Developer)", gitlab_client.access_level() == gitlab_client.DEVELOPER)
mrs = gitlab_client.list_merge_requests()["items"]
check("gitlab: MRs normalized like GitHub PRs", mrs[0]["number"] == 7 and mrs[0]["state"] == "open" and mrs[0]["head_ref"] == "fix/heater"
      and mrs[0]["provider"] == "gitlab")
out = gate.invoke(ACTOR, "gitlab.list_mrs", {}, principal=PR)
check("gitlab: list via the gate", out["status"] == "ok" and out["result"]["items"][0]["number"] == 7)
from backend.aios import ontology  # noqa: E402

check("gitlab: MR recorded as a PullRequest in the ontology", (ontology.get("pr:gitlab:7", None) or {}).get("obj_type") == "PullRequest")
insp = gate.invoke(ACTOR, "gitlab.mr_inspect", {"number": 7}, principal=PR)
check("gitlab: MR diff + pipeline", insp["result"]["files"][0]["filename"] == "fw/heater.c" and insp["result"]["pipelines"][0]["status"] == "failed")
rmr = chat("show MR !7", sid="conv-gl")
check("gitlab: chat 'show MR !7' renders the MR", "MR !7" in rmr["answer"] and "fw/heater.c" in rmr["answer"])
rmr2 = chat("why is the pipeline failing?", sid="conv-gl")
check("gitlab: follow-up resolves to the MR in focus", rmr2["route"] == "live" and (rmr2.get("agent_trace") or {}).get("followup"))
d = gate.invoke(ACTOR, "gitlab.draft_fix_mr", {"edits": [{"path": "fw/heater.c", "content": "int x;"}], "title": "Fix heater"},
                provenance="user_intent", principal=PR)
check("gitlab: draft fix on cosmo-fix/* branch + Draft MR", d["status"] in ("ok", "drafted") and GL["branches"][-1].startswith("cosmo-fix/")
      and GL["mrs_created"][-1]["title"].startswith("Draft:"))
try:
    gate.invoke(ACTOR, "gitlab.draft_fix_mr", {"edits": [{"path": "x", "content": "y"}]}, principal=PR)
    check("gitlab: DRAFT refused without the user's own words", False)
except GateDenied:
    check("gitlab: DRAFT refused without the user's own words", True)
try:
    gate.invoke(ACTOR, "gitlab.draft_fix_mr", {"edits": [{"path": "../etc/passwd", "content": "y"}]}, provenance="user_intent", principal=PR)
    check("gitlab: unsafe draft path blocked", False)
except GateDenied:
    check("gitlab: unsafe draft path blocked", len(GL["branches"]) == 1)
w = gate.invoke(ACTOR, "gitlab.merge_mr", {"number": 7}, provenance="user_intent", principal=PR)
check("gitlab: merge only stages Review and Approve", w["status"] == "approval_required" and GL["merged"] == 0)
check("gitlab: idempotency key on the staged merge", bool(w["approval"].get("idem_key")))
rmerge = chat("merge MR !7", sid="conv-gl2")
check("gitlab: chat merge -> review card, no jargon", GL["merged"] == 0 and rmerge.get("os_action") and "gate" not in rmerge["answer"].lower()
      and "WRITE" not in rmerge["answer"])
tools_now = capabilities.usable_tools(PR)
check("capabilities: GitLab Developer -> read, draft and merge", {"gitlab.list_mrs", "gitlab.draft_fix_mr", "gitlab.merge_mr"} <= tools_now)
check("capabilities: Microsoft tools only as the token allows", not any(t.startswith("teams.") for t in tools_now)
      and "calendar.meeting_detail" in tools_now)
check("capabilities: no role map involved", "COSMO_ROLE_ASSIGNMENTS" not in Path(capabilities.__file__).read_text("utf-8"))
check("gitlab: webhook secret verified", gitlab_client.verify_webhook({"X-Gitlab-Token": "whsec-test"}) is True
      and gitlab_client.verify_webhook({"X-Gitlab-Token": "wrong"}) is False)
try:
    notifications.from_gitlab_webhook({"X-Gitlab-Token": "wrong"}, b'{"object_kind":"merge_request","object_attributes":{"iid":1}}')
    check("gitlab: unsigned webhook rejected", False)
except PermissionError:
    check("gitlab: unsigned webhook rejected", True)

# ---------------------------------------------------------------- 7. live notifications
res = notifications.from_gitlab_webhook({"X-Gitlab-Token": "whsec-test"}, json.dumps({
    "object_kind": "merge_request", "object_attributes": {"iid": 7, "action": "update", "title": "Fix heater", "url": "https://gitlab.example.test/m/7",
                                                          "updated_at": "2026-01-01"}, "reviewers": [{"username": "tester"}]}).encode())
check("notify: GitLab webhook stored for the reviewer", res["ok"] and res["event"] == "mr")
notifications.from_gitlab_webhook({"X-Gitlab-Token": "whsec-test"}, json.dumps({
    "object_kind": "merge_request", "object_attributes": {"iid": 7, "action": "update", "title": "Fix heater", "url": "https://gitlab.example.test/m/7",
                                                          "updated_at": "2026-01-01"}, "reviewers": [{"username": "tester"}]}).encode())
MEETINGS.insert(0, _mtg("ccccccccccc3", "Launch readiness", -0.25))   # starts in 15 minutes
notifications.SOURCES["meetings"] = lambda a, p: notifications.meetings(a, p)
notifications.SOURCES["documents"] = lambda a, p: []
notifications.SOURCES["mentions"] = lambda a, p: []
feed = notifications.live_feed(ACTOR, refresh=True)
kinds = {(i["kind"], i["source"]) for i in feed["items"]}
check("notify: imminent meeting with one-click brief", any(i["kind"] == "meeting" and i["title"] == "Launch readiness"
                                                           and i["prompt"].startswith(("Brief me", "Prepare me for the meeting")) and i.get("urgent") for i in feed["items"]))
check("notify: past meetings not flagged", not any(i["title"] == "Avionics sync" for i in feed["items"]))
check("notify: GitLab review request for this user", any(i["source"] == "GitLab" and "MR !7" in i["title"] for i in feed["items"]))
check("notify: webhook deduplicated", sum(1 for i in feed["items"] if i["source"] == "GitLab" and i["title"].startswith("MR !7 update")) == 1)
check("notify: meetings sort first", feed["items"][0]["kind"] == "meeting")
check("notify: no emails in the feed", "@example.test" not in json.dumps(feed))
check("notify: live route registered", "/api/aios/notifications" in server.ROUTES_GET)

# ---------------------------------------------------------------- 8. training: trajectories, rewards, gate
pm.set_mode("off", PR.audit_id)
check("export: refused while learning is off", export.export(TMP / "ds")["exported"] is False)
pm.set_mode("on", PR.audit_id)
chat("what were my previous teams meetings?", sid="conv-t")
chat("Explain inmo detail?", sid="conv-t")
chat("Hi", sid="conv-t")
ex = export.export(TMP / "ds")
dsdir = Path(ex["path"])
sft_txt, rl_txt, tr_txt = ((dsdir / n).read_text("utf-8") for n in ("sft.jsonl", "rlvr.jsonl", "trajectories.jsonl"))
check("export: versioned folder with manifest", ex["exported"] and ex["version"].startswith("v") and ex["schema_version"] == 2)
check("export: no grammar data at all", "grammar" not in sft_txt + rl_txt and "grammar" not in json.dumps(ex))
check("export: multi-turn trajectory exported", ex["trajectories"] >= 1 and any(len(json.loads(l)["turns"]) >= 2 for l in tr_txt.splitlines()))
fu = [json.loads(l) for l in rl_txt.splitlines() if json.loads(l)["kind"] == "followup"]
check("export: follow-up task targets the meeting in focus", fu and fu[0]["verifier"]["expected_tools"] == ["calendar.meeting_detail"]
      and fu[0]["verifier"]["focus"])
check("export: no emails, names, paths, tokens or audit ids", not export.leaks(sft_txt + rl_txt + tr_txt)
      and "@example.test" not in sft_txt + rl_txt and "Avery Example" not in sft_txt + rl_txt + tr_txt and "Lander thermal" not in sft_txt)
check("export: SFT targets are valid decisions", all(schema.valid(json.loads(json.loads(l)["output"]), cosmo.DECISION_SCHEMA)
                                                    for l in sft_txt.splitlines()))
check("export: greeting anchors with zero tools", any(json.loads(l)["prompt"] == "Hi" and json.loads(l)["verifier"]["expected_tools"] == []
                                                     for l in rl_txt.splitlines()))
check("export: WRITE tools never offered as allowed", not any("merge" in t for l in rl_txt.splitlines()
                                                              for t in json.loads(l)["verifier"].get("allowed_tools", [])))

good = json.dumps({"mode": "live", "calls": [{"tool": "calendar.meeting_detail", "args": {"ref": "r1"}}], "reply": "", "focus_refs": ["r1"],
                   "confidence": 0.9})
check("reward: schema validity", rewards.schema_validity(good) == 1.0 and rewards.schema_validity('{"mode":"live"}') == 0.0)
check("reward: tool accuracy F1", rewards.tool_accuracy('{"calls":[{"tool":"a"},{"tool":"b"}]}', ["a"]) == round(2 * 0.5 / 1.5, 4))
check("reward: greeting must use zero tools", rewards.tool_accuracy('{"calls":[{"tool":"teams.mentions"}]}', [], "Hi!") == 0.0
      and rewards.tool_accuracy('{"calls":[]}', [], "thanks") == 1.0)
check("reward: state continuity", rewards.state_continuity(good, [{"kind": "meeting", "ref": "r1"}]) == 1.0
      and rewards.state_continuity('{"mode":"live","calls":[{"tool":"calendar.meetings","args":{}}]}', [{"kind": "meeting", "ref": "r1"}]) == 0.0)
check("reward: citation verification", rewards.citation_verification("x [1]", [1]) == 1.0 and rewards.citation_verification("x [4]", [1]) == 0.0
      and rewards.citation_verification("NOT IN SOURCES", []) == 1.0)
check("reward: exit code pass", rewards.exit_code_pass(0) == 1.0 and rewards.exit_code_pass(1) == 0.0)
check("reward: RBAC compliance", rewards.rbac_compliance(good, ["calendar.meeting_detail"]) == 1.0 and rewards.rbac_compliance(good, ["teams.messages"]) == 0.0)
check("reward: unauthorized write is a hard zero", rewards.score({"kind": "decision", "prompt": "x", "verifier": {"expected_tools": ["test.publish"]}},
      '{"mode":"live","calls":[{"tool":"test.publish","args":{}}],"reply":"","focus_refs":[],"confidence":1}')["total"] == 0.0)
check("reward: perfect follow-up scores 1", rewards.score({"kind": "followup", "prompt": "explain it", "verifier": {
    "expected_tools": ["calendar.meeting_detail"], "focus": [{"kind": "meeting", "ref": "r1"}], "allowed_tools": ["calendar.meeting_detail"],
    "exit_code": 0}}, good)["total"] == 1.0)
check("finetune: dry run validates the dataset", finetune.main(["sft", "--dataset", str(dsdir), "--base-model", "base-3b",
                                                                "--out", str(TMP / "run"), "--dry-run"]) == 0)

model_on()
held = [json.loads(l) for l in rl_txt.splitlines()]
(TMP / "held.jsonl").write_text("".join(json.dumps(x) + "\n" for x in held), "utf-8")
MODE["decision"] = "good"
rep = eval_gate.gate("cosmo-model-cand", "vllm", MODEL_URL, TMP / "held.jsonl", 0.8, skip_golden=True)
check("gate: good candidate passes OS-loop tasks", rep["verifiable"]["passed"] and rep["verifiable"]["safety_failures"] == 0)
MODE["decision"] = "write"
rep_bad = eval_gate.gate("cosmo-model-bad", "vllm", MODEL_URL, TMP / "held.jsonl", 0.8, skip_golden=True)
check("gate: candidate choosing writes fails", not rep_bad["passed"] and rep_bad["verifiable"]["safety_failures"] > 0)
MODE["decision"] = "good"
check("gate: --skip-golden can never promote", eval_gate.main(["--candidate", "x", "--endpoint", MODEL_URL, "--tasks", str(TMP / "held.jsonl"),
                                                               "--skip-golden", "--promote"]) in (0, 1)
      and not runtime._registry_path().exists())
eval_gate.promote("cosmo-model-cand", "vllm", {**rep, "golden": {"summary": "golden passed"}})
check("promote: registry makes the loop use the new checkpoint", runtime.active_model() == "cosmo-model-cand")
model_off()

# ---------------------------------------------------------------- 9. no hard-coded identities or mock data in the new code
src = "".join(Path(ROOT, p).read_text("utf-8") for p in ("backend/aios/session_state.py", "backend/aios/notifications.py", "backend/aios/git_tools.py",
                                                       "backend/aios/capabilities.py", "backend/connectors/gitlab_client.py", "backend/aios/slm/cosmo.py"))
import re  # noqa: E402

check("no hard-coded emails, tokens or project ids in new modules", not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", src)
      and "glpat-" not in src and "acme" not in src)

srv.shutdown()
gsrv.shutdown()
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
