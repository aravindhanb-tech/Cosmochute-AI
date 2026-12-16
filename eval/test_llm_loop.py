"""The live model <-> tool loop, end to end, with a fake OpenAI-compatible small model on 127.0.0.1 and a fake
Bedrock Converse client:
  text-only reply (zero tools, zero Sources) · tool_use -> tool_result -> final answer · multi-turn follow-up
  resolved from shared session state · history sent · capability-filtered tools · refusal of tools not offered ·
  bounded iterations · honest errors for HTTP 500 / unreachable / no model · schema normalization ·
  Bedrock adapter · Agent Skills loader (index, /invoke, disable-model-invocation, allowed-tools, scripts) ·
  /aios-live-debug round trip.
Synthetic example.test data only. Run: python eval/test_llm_loop.py"""

import dataclasses
import datetime as dt
import json
import os
import re
import socket
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="llm-loop-test-"))

CALLS: list[dict] = []          # every request body the fake model received
MODE = {"fail": 0, "loop_forever": False, "rogue": False}


def _last_user(msgs):
    return next((m["content"] for m in reversed(msgs) if m["role"] == "user"), "")


def policy(body):
    """A tiny deterministic 'model': greet without tools, fetch meetings, follow up from SESSION STATE."""
    msgs = body["messages"]
    tools = {t["function"]["name"] for t in body.get("tools") or []}
    q = _last_user(msgs).lower()
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    if MODE["rogue"] and not tool_msgs:
        return {"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "gitlab__merge_mr", "arguments": "{\"iid\": 1}"}}]}
    if MODE["loop_forever"]:
        return {"tool_calls": [{"id": f"c{len(tool_msgs)}", "type": "function",
                                "function": {"name": "calendar__meetings", "arguments": "{\"when\": \"past\"}"}}]}
    if q.strip() in ("hi", "hello", "thanks"):
        return {"content": "Hello! How can I help?"}
    if tool_msgs:
        data = json.loads(tool_msgs[-1]["content"])
        res = data.get("result") or {}
        if "meetings" in res:
            return {"content": "Your recent meetings:\n" + "\n".join(f"- {m['subject']}" for m in res["meetings"])}
        if "meeting" in res:
            m = res["meeting"] or {}
            return {"content": f"**{m.get('subject')}**\nAgenda:\n{res.get('agenda')}\nAttendees: "
                               + ", ".join(a["name"] for a in m.get("attendees", []))}
        if "error" in data:
            return {"content": f"I couldn't do that: {data['error']}"}
        return {"content": "Done."}
    if "meeting" in q and "calendar__meetings" in tools:
        return {"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "calendar__meetings", "arguments": "{\"when\": \"past\"}"}}]}
    if ("detail" in q or "inmo" in q or "second" in q) and "calendar__meeting_detail" in tools:
        sysmsg = msgs[0]["content"]
        state = json.loads(sysmsg.split("SESSION STATE (what this conversation is about):\n", 1)[1].split("\n\n", 1)[0])
        items = state.get("focus") or [e for e in state.get("entities", []) if e.get("kind") == "meeting"]
        pick = items[1] if "second" in q and len(items) > 1 else items[0]
        return {"tool_calls": [{"id": "c2", "type": "function",
                                "function": {"name": "calendar__meeting_detail", "arguments": json.dumps({"ref": pick["ref"]})}}]}
    return {"content": "I don't know."}


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])).decode())
        CALLS.append(body)
        if MODE["fail"]:
            MODE["fail"] -= 1
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error":"model crashed"}')
            return
        msg = {"role": "assistant", **policy(body)}
        out = {"choices": [{"message": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}]}
        raw = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


srv = HTTPServer(("127.0.0.1", 0), FakeModel)
threading.Thread(target=srv.serve_forever, daemon=True).start()
ENDPOINT = f"http://127.0.0.1:{srv.server_address[1]}/v1"

os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "llm-test", "COSMO_MEMORY_MODE": "off",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_TOKEN": "", "GITLAB_TOKEN": "", "GITLAB_PROJECT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "LOCAL_MODEL_ENDPOINT": "",
                   "COSMO_MODEL_PROVIDER": "openai", "COSMO_MODEL_ENDPOINT": ENDPOINT, "COSMO_MODEL_NAME": "cosmo-small-test"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "llm_test.db"

from backend.aios import agent, capabilities, gate, identity, llm_loop, router, session_state  # noqa: E402
from backend.aios.agent_skills import diagnostics, loader  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR = "me"
PR = identity.principal_from_claims(ACTOR, oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="tester@example.test",
                                    groups=[], profile={})
identity.resolve_principal = lambda a: PR
gate.identity.resolve_principal = lambda a: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
capabilities._microsoft = lambda actor_id: {"calendar.meetings", "calendar.meeting_detail"}
capabilities.clear()

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _mtg(ref, subject, hours_ago):
    s = NOW - dt.timedelta(hours=hours_ago)
    return {"ref": ref, "subject": subject, "start": s.isoformat(), "end": (s + dt.timedelta(minutes=45)).isoformat(), "tz": "UTC",
            "organizer": {"name": "Avery Example", "email": "avery@example.test"}, "you_organized": False, "your_response": "accepted",
            "attendees": [{"name": "Riley Example", "email": "riley@example.test", "response": "accepted", "type": "required"}],
            "teams_meeting": True, "online": True, "join_url": "", "web_link": "", "location": "", "cancelled": False,
            "type": "singleInstance", "provider": "teamsForBusiness"}


MEETINGS = [_mtg("aaaaaaaaaaa1", "Lander thermal review", 20), _mtg("bbbbbbbbbbb2", "Avionics sync", 26)]
DETAIL = []
gate.REGISTRY["calendar.meetings"] = dataclasses.replace(
    gate.REGISTRY["calendar.meetings"], handler=lambda c, a: {"window": "last 30 days", "meetings": MEETINGS, "total": 2, "missing": []})


def _detail(c, a):
    DETAIL.append(dict(a))
    m = next((x for x in MEETINGS if x["ref"] == a.get("ref")), None)
    return {"meeting": m, "agenda": "1. Radiator margins" if m and m["ref"].startswith("a") else "1. Bus voltage", "agenda_flags": [],
            "attachments": [], "links": [], "chat": [], "missing": []}


gate.REGISTRY["calendar.meeting_detail"] = dataclasses.replace(gate.REGISTRY["calendar.meeting_detail"], handler=_detail)
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(msg, sid="llm-1", history=None):
    return router.handle({"user": ACTOR, "message": msg, "tool_scope": "all", "session_id": sid, "history": history or []}, present, legacy)


# ---------------------------------------------------------------- 1. provider selection
d = llm_loop.diagnose()
check("small model selected when Bedrock is off", d["active"] == "openai" and d["model"] == "cosmo-small-test")
check("Bedrock reports why it is off", any("CLOUD_BEDROCK_ENABLED" in x or "boto3" in x or "credentials" in x for x in d["bedrock"]["problems"]))
check("restricted data never goes to Bedrock", llm_loop.provider_for("restricted").kind == "openai")

# ---------------------------------------------------------------- 2. text-only reply
CALLS.clear()
r = chat("Hi", sid="t-hi")
check("greeting answered by the model", "Hello" in r["answer"])
check("greeting: zero tool calls", r["tool_calls"] == 0 and not r["tool_steps"])
check("greeting: zero Sources", not r["sources"] and not r["source_cards"])
check("greeting: tools were offered (capability-filtered)",
      {t["function"]["name"] for t in CALLS[0]["tools"]} >= {"calendar__meetings", "calendar__meeting_detail"})
check("no keyword routing before the model", (r["agent_trace"] or {}).get("planner") == "openai model loop")
offered = {t["function"]["name"] for t in CALLS[0]["tools"]}
check("WRITE/DRAFT tools not offered for a plain question", not any(n.endswith(("merge_mr", "merge_pr", "draft_fix_mr", "draft_fix_pr"))
                                                                     for n in offered))
check("tools the user's credentials don't allow are not offered", "teams__mentions" not in offered and "github__list_prs" not in offered)
check("system prompt carries session state + skill index", "SESSION STATE" in CALLS[0]["messages"][0]["content"]
      and "m365-meetings-teams" in CALLS[0]["messages"][0]["content"])
check("user-only skills are not in the index", "git-merge-approve" not in CALLS[0]["messages"][0]["content"]
      and "aios-live-debug" not in CALLS[0]["messages"][0]["content"])

# ---------------------------------------------------------------- 3. tool_use -> tool_result -> final, then follow-ups
CALLS.clear()
r1 = chat("what were my previous teams meetings?", sid="t-mt")
check("tool round trip: answer lists real tool data", "Lander thermal review" in r1["answer"] and "Avionics sync" in r1["answer"])
check("tool round trip: two model calls (tool_use, then final)", len(CALLS) == 2 and CALLS[1]["messages"][-1]["role"] == "tool")
check("tool round trip: tool result carries the live data", "Lander thermal review" in CALLS[1]["messages"][-1]["content"])
check("tool round trip: one tool step recorded", r1["tool_calls"] == 1 and r1["agent_trace"]["tools"] == ["calendar.meetings"])
check("live data: no Sources panel", not r1["source_cards"])
CALLS.clear()
hist = [{"role": "user", "text": "what were my previous teams meetings?"}, {"role": "assistant", "text": r1["answer"]}]
r2 = chat("Explain inmo detail?", sid="t-mt", history=hist)
check("follow-up resolved from session state (ref, not a search)", DETAIL and DETAIL[-1].get("ref") == "aaaaaaaaaaa1")
check("follow-up answer has agenda + attendees", "Radiator margins" in r2["answer"] and "Riley Example" in r2["answer"])
check("follow-up never routed to Documents", r2["route"] != "documents" and r2.get("intent") != "documents")
check("history sent to the model", any(m["role"] == "assistant" and "Lander thermal review" in (m.get("content") or "")
                                       for m in CALLS[0]["messages"]))
r3 = chat("explain the second one", sid="t-mt")
check("ordinal follow-up -> second meeting", DETAIL[-1].get("ref") == "bbbbbbbbbbb2" and "Avionics sync" in r3["answer"])
st = session_state.load(session_state.key_for(PR, {"session_id": "t-mt"}))
check("session state updated by model-chosen tools", {e["ref"] for e in st["entities"] if e["kind"] == "meeting"} >= {"aaaaaaaaaaa1", "bbbbbbbbbbb2"})

# ---------------------------------------------------------------- 4. guard rails
MODE["rogue"] = True
CALLS.clear()
r = chat("what meetings did I have", sid="t-rogue")
MODE["rogue"] = False
check("tool not offered -> refused, never executed", "not available" in CALLS[1]["messages"][-1]["content"] and not r["os_action"])
MODE["loop_forever"] = True
CALLS.clear()
r = chat("meetings please", sid="t-loop")
MODE["loop_forever"] = False
check("bounded: at most 5 model calls", len(CALLS) == llm_loop.MAX_ITERATIONS == 5)
check("bounded: still a non-empty answer", bool(r["answer"].strip()))

# ---------------------------------------------------------------- 5. honest errors (never an empty reply)
MODE["fail"] = 1
r = chat("what were my previous teams meetings?", sid="t-500")
check("HTTP 500 -> fallback answer with a clear note", "couldn't be used" in r["answer"] and "HTTP 500" in r["answer"])
check("HTTP 500 -> still answers from built-in lookups", "Lander thermal review" in r["answer"])
os.environ["COSMO_MODEL_ENDPOINT"] = "http://127.0.0.1:%d/v1" % (lambda s: (s.bind(("127.0.0.1", 0)), s.getsockname()[1], s.close())[1])(socket.socket())
r = chat("tell me something about the roadmap", sid="t-down")
check("unreachable endpoint -> explained, not empty", "could not be reached" in r["answer"])
os.environ["COSMO_MODEL_ENDPOINT"] = ""
os.environ["COSMO_NATIVE_MODEL"] = "off"
r = chat("tell me something about the roadmap", sid="t-none")
os.environ["COSMO_NATIVE_MODEL"] = "on"
check("no model -> says so (points to /aios-live-debug)", "No AI model is connected" in r["answer"] and "/aios-live-debug" in r["answer"])
os.environ["COSMO_MODEL_ENDPOINT"] = ENDPOINT

# ---------------------------------------------------------------- 6. schema normalization
n = llm_loop.normalize_schema({"type": "object", "additionalProperties": False, "$schema": "x",
                               "properties": {"a": {"type": ["string", "null"], "format": "date"}, "b": {"type": "array"},
                                              "c": {"oneOf": [{"type": "string"}]}}, "required": ["a", "zzz"]})
check("schema: unsupported keys stripped", "additionalProperties" not in n and "$schema" not in n and "format" not in n["properties"]["a"])
check("schema: nullable union -> single type", n["properties"]["a"]["type"] == "string")
check("schema: arrays always get items", n["properties"]["b"]["items"]["type"] == "object")
check("schema: required only names real properties", n["required"] == ["a"])
specs = llm_loop.tool_specs(list(gate.REGISTRY))
check("every registered tool has a provider-safe name + object schema",
      all(re.match(r"^[a-zA-Z0-9_-]{1,64}$", s["name"]) and s["schema"]["type"] == "object" for s in specs) and len(specs) >= 25)

# ---------------------------------------------------------------- 7. Bedrock Converse adapter (fake client)


class FakeBedrock:
    def __init__(self):
        self.calls = []

    def converse(self, **kw):
        self.calls.append(kw)
        last = kw["messages"][-1]["content"][0]
        if "toolResult" in last:
            res = last["toolResult"]["content"][0]["json"]["result"]
            return {"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [
                {"text": "Meetings: " + ", ".join(m["subject"] for m in res["meetings"])}]}}}
        return {"stopReason": "tool_use", "output": {"message": {"role": "assistant", "content": [
            {"toolUse": {"toolUseId": "tu1", "name": "calendar__meetings", "input": {"when": "past"}}}]}}}


fb = FakeBedrock()
run_ = agent.Run(ACTOR, PR)
res = llm_loop.run(ACTOR, "my meetings", PR, run_, provider=llm_loop.Provider("bedrock", "test-model", "bedrock:test"), client=fb)
check("bedrock: toolConfig sent with normalized schemas", "toolConfig" in fb.calls[0]
      and all(t["toolSpec"]["inputSchema"]["json"]["type"] == "object" for t in fb.calls[0]["toolConfig"]["tools"]))
check("bedrock: tool_use -> toolResult -> final", "Lander thermal review" in res.text and res.tools == ["calendar.meetings"]
      and res.stop_reasons == ["tool_use", "end_turn"])

# ---------------------------------------------------------------- 8. Agent Skills loader
names = {s.name: s for s in loader.all_skills()}
check("skills: the five skills load", set(names) >= {"m365-meetings-teams", "sharepoint-doc-brief", "git-issue-pr-fix", "git-merge-approve", "aios-live-debug"})
check("skills: write skill is user-only", names["git-merge-approve"].model_invocable is False)
check("skills: model can't load a user-only skill", "error" in loader.handle_tool("skill.load", {"name": "git-merge-approve"}))
check("skills: model can load a listed skill", "calendar.meeting_detail" in loader.handle_tool("skill.load", {"name": "m365-meetings-teams"}).get("instructions", ""))
check("skills: match by description", (loader.match("who attended my teams meeting yesterday") or names["aios-live-debug"]).name == "m365-meetings-teams")
check("skills: never auto-matches a user-only skill", loader.match("merge the pull request and approve the change request") is None
      or loader.match("merge the pull request and approve the change request").model_invocable)
sk, rest = loader.invoked("/git-issue-pr-fix why is CI failing")
check("skills: /name invocation parsed", sk and sk.name == "git-issue-pr-fix" and rest == "why is CI failing")
check("skills: allowed-tools keeps only OS tools", "Read" not in names["git-issue-pr-fix"].allowed_tools and "gitlab.list_mrs" in names["git-issue-pr-fix"].allowed_tools)
check("skills: allowed-tools restricts offered tools", llm_loop.offered_tools(PR, "x", ["calendar.meeting_detail"]) == ["calendar.meeting_detail"])
out = loader.run_script(names["m365-meetings-teams"], "scope_check.py", {"scopes": ["Calendars.Read"]}, in_process=True)
check("skills: script output is structured", out["capabilities"]["calendar"] is True and out["missing"]["chat_messages"] == "Chat.Read")
out = loader.run_script(names["sharepoint-doc-brief"], "citation_check.py")
check("skills: isolated script run returns JSON", isinstance(out, dict) and "ok" in out)
check("skills: unknown script refused", loader.run_script(names["m365-meetings-teams"], "../x.py")["ok"] is False)
CALLS.clear()
r = chat("/m365-meetings-teams what were my previous teams meetings?", sid="t-skill")
check("skills: /skill loads its body into the prompt", "ACTIVE SKILL:\n/m365-meetings-teams" in CALLS[0]["messages"][0]["content"])
check("skills: tools limited to the skill's allowed-tools", {t["function"]["name"] for t in CALLS[0]["tools"]} <=
      {"calendar__meetings", "calendar__meeting_detail", "skill__load"})
check("skills: answered", "Lander thermal review" in r["answer"])

# ---------------------------------------------------------------- 9. /aios-live-debug (deterministic + real round trip)
r = chat("/aios-live-debug", sid="t-debug")
check("live debug: every check reported", all(c in r["answer"] for c in ("model provider", "tool schemas", "usable tools", "live tool call", "model round trip")))
rep = diagnostics.verify(ACTOR, PR)
by = {c["check"]: c for c in rep["checks"]}
check("live debug: provider ok", by["model provider"]["ok"])
check("live debug: real round trip used a tool", by["model round trip"]["ok"] and "calendar.meetings" in by["model round trip"]["detail"])
check("live debug: no emails or tokens in output", "@example.test" not in json.dumps(rep) and "Bearer" not in json.dumps(rep))

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", *FAIL, sep="\n  ")
sys.exit(1 if FAIL else 0)
