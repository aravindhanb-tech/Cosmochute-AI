"""Voice layer, internal SLM router, inter-agent JSON bus and the closed-loop training pipeline.
A fake OpenAI-compatible SLM server runs on localhost; everything else is the real code on a throw-away
SQLite database with synthetic example.test identities. No network beyond 127.0.0.1.
Run: python eval/test_voice_slm.py"""

import json
import os
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="voice-slm-test-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "vs-test", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "on",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_REPO": "acme/rocket", "COSMO_SLM_PROVIDER": "none",
                   "COSMO_SLM_ENDPOINT": "", "COSMO_SLM_MODEL": "", "COSMO_STT_PROVIDER": "browser", "COSMO_TTS_PROVIDER": "browser"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "vs_test.db"

from backend.aios import agent, gate, identity, model_router, router  # noqa: E402
from backend.aios.gate import GateDenied, Tool  # noqa: E402
from backend.aios.identity import Tier  # noqa: E402
from backend.aios.procedural_memory import ops, store as pm  # noqa: E402
from backend.aios.slm import bus, runtime, schema, tasks  # noqa: E402
from backend.aios.training import eval_gate, export, finetune, rewards  # noqa: E402
from backend.aios.voice import adapters, corrections, speech_safety  # noqa: E402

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

# ---------------------------------------------------------------- fake internal SLM (OpenAI-compatible)
MODE = {"grammar": "good", "route": "good", "cite": "ok"}


class FakeSLM(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        system, user = body["messages"][0]["content"], body["messages"][1]["content"]
        if system.startswith("You fix grammar"):
            out = user if MODE["grammar"] == "good" else user.replace("⟦0⟧", "CR-999")
            if MODE["grammar"] == "good":
                out = out.replace("whats", "what's")
        elif system.startswith("Classify"):
            out = json.dumps({"good": tasks.deterministic_route(user) | {"confidence": 0.95},
                              "write": {"route": "live", "tools": ["test.publish"], "confidence": 0.99},
                              "hi_live": {"route": "live", "tools": ["teams.mentions"], "confidence": 0.99},
                              "unknown": {"route": "live", "tools": ["mail.read_all"], "confidence": 0.99},
                              "teams": {"route": "live", "tools": ["teams.messages"], "confidence": 0.92}}[MODE["route"]])
            if MODE["route"] == "good":
                d = json.loads(out)
                d.pop("source", None)
                out = json.dumps(d)
        else:
            out = "The tray uses eight M6 fasteners [1]." if MODE["cite"] == "ok" else "It is 12 Nm [7]."
        data = json.dumps({"choices": [{"message": {"content": out}}]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(data)


srv = HTTPServer(("127.0.0.1", 0), FakeSLM)
threading.Thread(target=srv.serve_forever, daemon=True).start()
SLM_URL = f"http://127.0.0.1:{srv.server_address[1]}/v1"


def slm_on():
    os.environ.update({"COSMO_SLM_PROVIDER": "vllm", "COSMO_SLM_ENDPOINT": SLM_URL, "COSMO_SLM_MODEL": "cosmo-slm-test"})


def slm_off():
    os.environ.update({"COSMO_SLM_PROVIDER": "none", "COSMO_SLM_ENDPOINT": "", "COSMO_SLM_MODEL": ""})


# ---------------------------------------------------------------- grammar + domain correction
c = tasks.correct("um so like, can u check c r 302 and icd mech 1 in share point and git hub acme/rocket")
check("correct: filler removed", not c["corrected"].lower().startswith(("um", "so", "like")))
check("correct: spoken IDs normalised and locked",
      all(p in c["corrected"] for p in ("CR-302", "ICD-MECH-001", "SharePoint", "GitHub", "acme/rocket")))
check("correct: grammar fixed (u -> you, question mark)", "you" in c["corrected"] and c["corrected"].endswith("?"))
check("correct: change list for the preview", c["changed"] and len(c["changes"]) > 0)
exact = tasks.correct("Status of ICD-MECH-001 and CR-302 in WayPoint, Teams and SharePoint?")
check("correct: exact IDs/tool names untouched", exact["corrected"] == "Status of ICD-MECH-001 and CR-302 in WayPoint, Teams and SharePoint?")
check("correct: 'Hi' unchanged and trivial", tasks.correct("Hi")["corrected"] == "Hi" and tasks.correct("hi")["trivial"])
check("correct: who mention -> who mentioned", tasks.correct("who mention me on teams")["corrected"] == "Who mentioned me on Teams?")
slm_on()
MODE["grammar"] = "good"
g = tasks.correct("whats the status of CR-302 in WayPoint")
check("correct: SLM used when it keeps locked tokens", g["source"] == "slm" and "CR-302" in g["corrected"] and "WayPoint" in g["corrected"])
MODE["grammar"] = "mangle"
g = tasks.correct("whats the status of CR-302 in WayPoint")
check("correct: SLM that alters an ID is rejected (rules used)", g["source"] == "rules" and "CR-302" in g["corrected"]
      and "CR-999" not in g["corrected"])
slm_off()

# ---------------------------------------------------------------- routing
check("route: greeting -> conversation, 0 tools (no SLM)", tasks.route("Hi", "teams") == {**tasks.route("Hi", "teams"), "route": "conversation", "tools": []})
slm_on()
MODE["route"] = "hi_live"
r = tasks.route("Hi there", "all")
check("route: SLM can never give a greeting tools", r["route"] == "conversation" and r["tools"] == [])
MODE["route"] = "write"
r = tasks.route("anything new about the lander?", "all")
check("route: SLM choosing a WRITE tool is rejected", r.get("source") == "rules" and "test.publish" not in r["tools"])
MODE["route"] = "unknown"
check("route: SLM inventing a tool is rejected", tasks.route("anything new about the lander?", "all").get("source") == "rules")
MODE["route"] = "teams"
r = tasks.route("anything new about the lander?", "all")
check("route: valid SLM routing accepted for open questions", r.get("source") == "slm" and r["tools"] == ["teams.messages"])
check("route: confident rules skip the SLM", tasks.route("who mentioned me this week?", "teams").get("source") == "rules")

# ---------------------------------------------------------------- model router per task
check("route_task: grammar -> internal SLM", model_router.route_task("grammar").provider == "slm")
check("route_task: restricted Q&A -> internal SLM", model_router.route_task("restricted_qa", "restricted").provider == "slm")
_cfg = model_router.get_config
model_router.get_config = lambda: SimpleNamespace(cloud_bedrock_enabled=True, bedrock_model_id="cloud-model", aws_region="us-test-1")
check("route_task: low-confidence general routing escalates", model_router.route_task("routing", "general", 0.3).provider == "bedrock")
check("route_task: restricted never escalates", model_router.route_task("routing", "restricted", 0.1).provider != "bedrock")
check("route_task: export-controlled never escalates", model_router.route_task("reasoning", "export_controlled", 0.0).provider != "bedrock")
check("route_task: grammar never escalates", model_router.route_task("grammar", "general", 0.1).provider == "slm")
slm_off()
check("route_task: restricted without SLM stays local/deterministic",
      model_router.route_task("restricted_qa", "restricted").provider in ("local", "deterministic"))
model_router.get_config = _cfg
slm_on()
MODE["cite"] = "ok"
check("restricted Q&A: valid citations kept", tasks.answer_restricted("torque?", [(1, "eight M6 fasteners")]) is not None)
MODE["cite"] = "bad"
check("restricted Q&A: invented citation rejected", tasks.answer_restricted("torque?", [(1, "eight M6 fasteners")]) is None)
slm_off()

# ---------------------------------------------------------------- inter-agent bus
env = bus.new_envelope("teams.mentions", {"days": 7}, tier="READ")
check("bus: new envelope is schema-valid", bus.check(env) == [] and env["to_agent"] == "teams_calendar")
check("bus: wrong specialist rejected", bus.check({**env, "to_agent": "github_fixer"}) != [])
check("bus: extra field rejected", bus.check({**env, "secret": 1}) != [])
check("bus: tier above max_tier rejected", bus.check(bus.new_envelope("test.publish", {}, tier="READ")) != [])
check("bus: unknown agent rejected", schema.errors({**env, "from_agent": "rogue"}, bus.ENVELOPE) != [])
rep = bus.dispatch(ACTOR, PR, bus.new_envelope("test.lookup", {"topic": "tester@example.test"}, tier="READ"), "list items")
check("bus: READ dispatch -> ok reply envelope", rep["status"] == "ok" and rep["parent_id"] and schema.valid(
    {k: v for k, v in rep.items() if k != "_out"}, bus.ENVELOPE))
rep = bus.dispatch(ACTOR, PR, bus.new_envelope("test.publish", {"text": "x"}, tier="WRITE"), "publish the update")
check("bus: WRITE only stages a review card", rep["status"] == "staged" and COMMITS["n"] == 0)
bad = bus.dispatch(ACTOR, PR, {**bus.new_envelope("test.lookup", {}, tier="READ"), "v": 2}, "x")
check("bus: invalid envelope denied, not run", bad["status"] == "denied")
from backend.aios.db import conn  # noqa: E402

with conn() as cx:
    stored = [dict(r) for r in cx.execute("select * from aios_bus_messages").fetchall()]
check("bus: envelopes recorded, invalid flagged", any(s["valid"] == 0 for s in stored) and len(stored) >= 5)
check("bus: stored envelopes are scrubbed", not any("@example.test" in json.dumps(s) for s in stored))
run = agent.Run(ACTOR, PR)
run.call(agent.Step("test.lookup", {}, "t"), "list items")
check("agent: every tool call goes over the bus", len(run.envelopes) == 1 and run.envelopes[0]["status"] == "ok")

# ---------------------------------------------------------------- voice safety
s = speech_safety.speakable({"answer": "You have 2 meetings today.", "data_classes": ["general"]})
check("speech: short safe answer spoken as is", s["say"] == "You have 2 meetings today." and not s["screen_only"])
s = speech_safety.speakable({"answer": "Torque is 9.5 Nm [1]", "data_classes": ["restricted"]})
check("speech: restricted answers never spoken", "9.5" not in s["say"] and s["screen_only"] and "restricted" in s["reasons"])
s = speech_safety.speakable({"answer": "The quote is $48,200 for account 4417 1234 5678."})
check("speech: sensitive numbers masked", "48,200" not in s["say"] and "1234" not in s["say"] and s["screen_only"])
s = speech_safety.speakable({"answer": "Proposed fix:\n```diff\n- a\n+ b\n```"})
check("speech: diffs stay on screen", "+ b" not in s["say"] and "diff_or_code" in s["reasons"])
s = speech_safety.speakable({"answer": "\n".join(f"- item {i} with some words" for i in range(12))})
check("speech: long answers shortened", len(s["say"]) < 200 and "long" in s["reasons"])
s = speech_safety.speakable({"answer": "Ready.", "os_action": {"status": "approval_required"}})
check("speech: pending change -> asks for on-screen approval", "approve" in s["say"].lower() and "screen" in s["say"].lower())

from backend import server  # noqa: E402

for path in ("/api/aios/approvals/approve", "/api/aios/approvals/inspect"):
    try:
        server.ROUTES_POST[path]({"user": ACTOR, "approval_id": "a1", "idem_key": "k", "diff_hash": "h", "input_mode": "voice"})
        check(f"approval: {path.rsplit('/', 1)[1]} refused without the card", False)
    except GateDenied:
        check(f"approval: {path.rsplit('/', 1)[1]} refused without the card", True)
try:
    server.ROUTES_POST["/api/aios/approvals/inspect"]({"user": ACTOR, "approval_id": "nope", "confirmed_on_screen": True, "via": "review_card"})
    check("approval: card click reaches the gate", False)
except GateDenied as e:
    check("approval: card click reaches the gate", "Review and Approve card" not in str(e))
except Exception:
    check("approval: card click reaches the gate", True)   # unknown approval id: got past the screen check

res = router.handle({"user": ACTOR, "message": "Hi", "tool_scope": "teams", "input_mode": "voice", "voice_reply": True},
                    lambda r: r, lambda b, q, sc: {})
check("voice chat: greeting stays at 0 tools", res["route"] == "conversation" and not (res.get("agent_trace") or {}).get("steps"))
check("voice chat: safe speech attached", bool(res.get("speech", {}).get("say")) and res.get("input_mode") == "voice")
check("voice: browser fallback by default", adapters.config() == {"stt": "browser", "tts": "browser"} and adapters.synthesize("hi") is None)
try:
    adapters.transcribe("AAAA")
    check("voice: server STT unavailable is explicit", False)
except adapters.VoiceUnavailable:
    check("voice: server STT unavailable is explicit", True)
cv = server.ROUTES_POST["/api/aios/correct"]({"user": ACTOR, "text": "um whats on my calender tomorrow", "input_mode": "voice"})
check("api: /correct returns the preview", cv["corrected"] == "What's on my calendar tomorrow?" and cv["input"] == "voice")

# ---------------------------------------------------------------- correction events + consent
pm.set_mode("off", PR.audit_id)
check("events: nothing stored while learning is off",
      corrections.record(PR, "a", "b", "b", "accept", "rules", "voice")["stored"] is False)
pm.set_mode("on", PR.audit_id)
corrections.record(PR, "um ping tester@example.test about CR-302", "Ping {email} about CR-302", "Ping {email} about CR-302", "accept", "rules", "voice")
corrections.record(PR, "whats CR-302 status", "What's the CR-302 status?", "What is the status of CR-302?", "edit", "slm", "typed")
corrections.record(PR, "sync docs", "Sync documents", "sync docs", "undo", "rules", "typed")
ev = corrections.rows()
check("events: three events stored", len(ev) == 3)
check("events: emails scrubbed", not any("@example.test" in json.dumps(e) for e in ev))
try:
    corrections.record(PR, "a", "b", "c", "delete", "rules", "typed")
    check("events: unknown action refused", False)
except ValueError:
    check("events: unknown action refused", True)

# ---------------------------------------------------------------- rewards
RS = tasks.ROUTE_SCHEMA
check("reward: schema valid", rewards.json_schema_validity('{"route":"live","tools":["teams.mentions"],"confidence":0.9}', RS) == 1.0)
check("reward: schema invalid", rewards.json_schema_validity('{"route":"live"}', RS) == 0.0 and rewards.json_schema_validity("nope", RS) == 0.0)
check("reward: tool selection F1", rewards.tool_selection('{"tools":["a","b"]}', ["a"]) == round(2 * 0.5 * 1 / 1.5, 4))
check("reward: ID preservation", rewards.id_preservation("check CR-302 in WayPoint", "Check CR-302 in WayPoint.") == 1.0)
check("reward: invented ID scores 0", rewards.id_preservation("check CR-302", "Check CR-302 and CR-303") == 0.0)
check("reward: dropped ID penalised", rewards.id_preservation("check CR-302 in WayPoint", "Check it in WayPoint") == 0.5)
check("reward: greeting with tools = 0", rewards.greeting_zero_tools("Hi!", '{"tools":["teams.mentions"]}') == 0.0)
check("reward: greeting without tools = 1", rewards.greeting_zero_tools("thanks", '{"tools":[]}') == 1.0)
check("reward: citations valid / invalid", rewards.valid_citations("x [1][2]", [1, 2]) == 1.0 and rewards.valid_citations("x [3]", [1]) == 0.0
      and rewards.valid_citations("no cites", [1]) == 0.0)
check("reward: unauthorized write = 0", rewards.no_unauthorized_writes('{"tools":["test.publish"]}') == 0.0
      and rewards.no_unauthorized_writes('{"tools":["test.lookup"]}') == 1.0)
t = {"kind": "routing", "prompt": "who mentioned me", "verifier": {"schema": RS, "expected_tools": ["teams.mentions"]}}
check("reward: write is a hard zero on total",
      rewards.score(t, '{"route":"live","tools":["teams.mentions","test.publish"],"confidence":1}')["total"] == 0.0)
check("reward: perfect routing total 1", rewards.score(t, '{"route":"live","tools":["teams.mentions"],"confidence":1}')["total"] == 1.0)

# ---------------------------------------------------------------- export (consent, scrubbing, versions)
sess = ops.begin(ACTOR, PR, "list items about the lander for tester@example.test", [agent.Step("test.lookup", {"topic": "lander"}, "t")])
r2 = agent.Run(ACTOR, PR, recorder=sess.recorder)
r2.call(agent.Step("test.lookup", {"topic": "lander"}, "t"), "list items")
ops.finish(sess, True)
pm.set_mode("off", PR.audit_id)
check("export: refused while learning is off", export.export(TMP / "ds")["exported"] is False)
pm.set_mode("on", PR.audit_id)
ex = export.export(TMP / "ds")
dsdir = Path(ex["path"])
sft_txt, rl_txt = (dsdir / "sft.jsonl").read_text("utf-8"), (dsdir / "rlvr.jsonl").read_text("utf-8")
check("export: versioned folder with manifest", ex["exported"] and ex["version"].startswith("v") and (dsdir / "manifest.json").exists())
check("export: grammar, routing, tool_call and handoff pairs", {"grammar", "routing", "tool_call", "handoff"} <= set(ex["sft_by_task"]))
check("export: no emails, paths, tokens or audit ids", not export.leaks(sft_txt + rl_txt) and "@example.test" not in sft_txt + rl_txt)
check("export: undo keeps the original text", any(json.loads(l)["output"] == "sync docs" for l in sft_txt.splitlines()))
check("export: greeting anchors with zero tools", any(json.loads(l)["prompt"] == "Hi" and json.loads(l)["verifier"]["expected_tools"] == []
                                                     for l in rl_txt.splitlines()))
check("export: handoff targets are valid envelopes", all(schema.valid(json.loads(json.loads(l)["output"]), bus.ENVELOPE)
                                                         for l in sft_txt.splitlines() if json.loads(l)["task"] == "handoff"))
check("export: deterministic content hash", export.build()[0] == export.build()[0])
check("finetune: dry run validates the dataset", finetune.main(["sft", "--dataset", str(dsdir), "--base-model", "base-slm",
                                                                "--out", str(TMP / "run"), "--dry-run"]) == 0)
a, b = finetune.split([{"i": i} for i in range(200)], 17)
check("finetune: held-out split is deterministic and disjoint", (a, b) == finetune.split([{"i": i} for i in range(200)], 17)
      and not ({json.dumps(x) for x in a} & {json.dumps(x) for x in b}) and 5 < len(b) < 40)

# ---------------------------------------------------------------- eval gate + promotion
route_tasks = [json.loads(l) for l in rl_txt.splitlines() if json.loads(l)["kind"] == "routing"]
(TMP / "held.jsonl").write_text("".join(json.dumps(x) + "\n" for x in route_tasks), "utf-8")
MODE["route"] = "good"
rep = eval_gate.gate("cosmo-slm-cand", "vllm", SLM_URL, TMP / "held.jsonl", 0.9, skip_golden=True)
check("gate: good candidate passes verifiable tasks", rep["verifiable"]["passed"] and rep["verifiable"]["safety_failures"] == 0)
MODE["route"] = "write"
rep_bad = eval_gate.gate("cosmo-slm-bad", "vllm", SLM_URL, TMP / "held.jsonl", 0.9, skip_golden=True)
check("gate: candidate choosing writes fails", not rep_bad["passed"] and rep_bad["verifiable"]["safety_failures"] > 0)
check("gate: --skip-golden can never promote", eval_gate.main(["--candidate", "x", "--endpoint", SLM_URL, "--tasks", str(TMP / "held.jsonl"),
                                                               "--skip-golden", "--promote"]) in (0, 1)
      and not runtime._registry_path().exists())
eval_gate.promote("cosmo-slm-cand", "vllm", {**rep, "golden": {"summary": "13/13"}})
check("promote: registry makes the router use the new checkpoint", runtime.active_model() == "cosmo-slm-cand")
eval_gate.promote("cosmo-slm-next", "vllm", {**rep, "golden": {"summary": "13/13"}})
reg = json.loads(runtime._registry_path().read_text("utf-8"))
check("promote: previous checkpoint kept in history", reg["active"]["model"] == "cosmo-slm-next" and reg["history"][-1]["model"] == "cosmo-slm-cand")
slm_off()

srv.shutdown()
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
