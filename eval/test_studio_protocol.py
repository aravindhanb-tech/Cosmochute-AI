"""Phase 4: turn envelope, Studio, Teams Adaptive Cards, personalization.

  (a) multimodal turn envelope validation (text, mic transcript, file attachment, translation)
  (b) generating and patching a Studio artifact grounded in live tool data
  (c) a Teams Adaptive Card for a paused approval interrupt (per-person, Inspect Diff -> Approve & Commit)
  (d) no speech playback anywhere, and Sources only for real retrieved documents

Synthetic data (example.test), stubbed connectors, throw-away state, no network.
Run: python eval/test_studio_protocol.py"""

import base64
import dataclasses
import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="studio-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "studio", "LOCAL_MODEL_ENDPOINT": "", "LOCAL_MODEL_ID": "",
                   "COSMO_MEMORY_MODE": "on", "MICROSOFT_ALLOWED_ACCOUNTS": "a@example.test,b@example.test",
                   "COSMO_MODEL_PROVIDER": "none", "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": "gh-test-token", "GITHUB_REPO": "example-org/rover",
                   "GITHUB_API_URL": "http://127.0.0.1:9", "AURORA_PG_DSN": "", "COSMO_CHECKPOINT_DSN": "", "COSMO_CHECKPOINT": "",
                   "COSMO_KERNEL": "on", "COSMO_CODEMODE": "off", "COSMO_MEMORY_DSN": "", "COSMO_MEMORY_QUEUE_URL": "",
                   "COSMO_MEMORY_EVENT_BUS": "", "TEAMS_BOT_APP_ID": "", "PUBLIC_APP_URL": "", "BEDROCK_MODEL_ID": "",
                   "BEDROCK_MODEL_ID_LIGHT": "", "BEDROCK_MODEL_ID_HEAVY": "", "COSMO_LOCAL_MODEL_HOSTS": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "studio.db"

from backend.aios import capabilities, gate, identity, router, studio  # noqa: E402
from backend.aios.memory import consolidator  # noqa: E402
from backend.aios.protocol import envelope, personalize, teams_cards  # noqa: E402
from backend.aios.router import semantic_router  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


A = identity.principal_from_claims("alice", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="a@example.test", groups=[],
                                   profile={}, extra_ids=("github:example-org/rover",))
B = identity.principal_from_claims("bob", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="b@example.test", groups=[],
                                   profile={"preferredLanguage": "fr-FR"}, extra_ids=("github:example-org/rover",))
PRS = {"alice": A, "bob": B}
identity.resolve_principal = lambda a, **k: PRS[a]
gate.identity.resolve_principal = lambda a, **k: PRS[a]
store.users = lambda: [{"user_id": u, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                        "is_primary_role": True} for u in PRS]
store.user = lambda uid: next(x for x in store.users() if x["user_id"] == uid)
capabilities._microsoft = lambda a: {"teams.messages", "teams.chats", "calendar.meetings"}
capabilities._github = lambda: {"github.list_issues", "github.issue", "github.create_issue"}
capabilities._CACHE.clear()
COMMITS = []


def stub(name, fn):
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=lambda ctx, args: fn(args))


ISSUES = [{"number": 40 + i, "title": f"Dust seal wear {i}" if i < 3 else f"Telemetry gap <b>{i}</b>", "state": "open", "labels": [],
           "html_url": f"https://github.example.test/example-org/rover/issues/{40 + i}", "user": "riley-example",
           "updated_at": "2026-12-15T09:00:00Z", "comments": 0, "assignees": [], "body": "x"} for i in range(5)]
stub("github.list_issues", lambda a: {"items": list(ISSUES), "label": "Open issues", "recent": True, "repo": "example-org/rover",
                                      "state": a.get("state", "open"), "total": len(ISSUES)})
stub("teams.messages", lambda a: {"messages": [{"ref": "m1", "from": "Riley Example", "where": "Rover Ops", "kind": "chat",
                                                "when": "2026-12-16T08:00:00Z", "snippet": "Wheel test moved to Friday", "web_url": ""}],
                                  "window": "last 7 days", "missing": [], "errors": []})
gate.REGISTRY["github.create_issue"] = dataclasses.replace(
    gate.REGISTRY["github.create_issue"],
    preview=lambda ctx, p: {"title": f"Create issue: {p.get('title', '')}", "target": "example-org/rover",
                            "summary": [["Repository", "example-org/rover"], ["Title", p.get("title", "")]],
                            "diff": f"+ title: {p.get('title', '')}\n+ body: {p.get('body', '')}"},
    commit=lambda ctx, p: (COMMITS.append(dict(p)), {"issue": {"number": 100 + len(COMMITS), "title": p.get("title", "")}})[1])
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(user, body):
    r = router.handle({"user": user, "tool_scope": "all", **body}, present, legacy)
    consolidator.worker().drain(15)
    return r


def refused(body, who=A, needle=""):
    try:
        envelope.parse(body, who)
        return False
    except envelope.EnvelopeError as e:
        return needle.lower() in str(e).lower()


PDF = base64.b64encode(b"%PDF-1.4 synthetic test file").decode()

# ---------------------------------------------------------------- (a) envelope
env = envelope.parse({"user": "alice", "message": "what changed?", "session_id": "t1"}, A)
check("(a) legacy chat body becomes a text modality", [m.kind for m in env.modalities] == ["text"] and env.text == "what changed?"
      and env.user_identity == A.audit_id and env.thread_id == "t1")
env = envelope.parse({"user": "alice", "modalities": [{"kind": "voice_transcript", "text": "show my meetings"},
                                                      {"kind": "file", "name": "EX-ICD-002.pdf", "mime": "application/pdf", "data": PDF},
                                                      {"kind": "image", "name": "board.png", "mime": "image/png",
                                                       "data": base64.b64encode(b"\x89PNG....").decode()}],
                      "target_language": "de", "thread_id": "t2"}, A)
body = envelope.to_chat_body(env, {"user": "alice"})
check("(a) mic transcript + file + image parsed", env.voice and [m.kind for m in env.modalities] == ["voice_transcript", "file", "image"]
      and env.modalities[1].size == len(b"%PDF-1.4 synthetic test file") and body["input_mode"] == "voice"
      and [a["name"] for a in body["attachments"]] == ["EX-ICD-002.pdf", "board.png"])
check("(a) payload bytes never appear in the envelope summary", "data" not in json.dumps(env.summary()) and PDF not in json.dumps(env.summary()))
check("(a) audio is refused (mic-only voice)", refused({"modalities": [{"kind": "file", "name": "a.wav", "mime": "audio/wav", "data": PDF}]},
                                                       needle="transcript")
      and refused({"message": "hi", "audio_base64": PDF}, needle="transcript") and refused({"modalities": [{"kind": "voice", "text": "x"}]}))
check("(a) bad parts refused", refused({"modalities": []}) and refused({"modalities": [{"kind": "text", "text": "  "}]})
      and refused({"modalities": [{"kind": "file", "name": "../x.pdf", "mime": "application/pdf", "data": PDF}]})
      and refused({"modalities": [{"kind": "file", "name": "x.exe", "mime": "application/x-msdownload", "data": PDF}]})
      and refused({"modalities": [{"kind": "file", "name": "x.pdf", "mime": "application/pdf", "data": "!!notbase64"}]}))
check("(a) target_language must be a language code", refused({"message": "hi", "target_language": "German!"})
      and envelope.parse({"message": "hi", "target_language": "pt-BR"}, A).target_language == "pt-BR")
check("(a) a message can't claim another person's identity", refused({"message": "hi", "user_identity": B.audit_id}, needle="different"))
check("(a) an agent posts only for the signed-in person",
      refused({"message": "hi", "author": {"kind": "agent", "name": "waypoint_ops", "on_behalf_of": B.audit_id}})
      and envelope.parse({"message": "hi", "author": {"kind": "agent", "name": "waypoint_ops", "on_behalf_of": A.audit_id}}, A).author["kind"] == "agent")
check("(a) no sign-in, no turn", refused({"message": "hi"}, who=None, needle="sign in"))
check("(a) Studio edit needs a valid artifact", refused({"message": "x", "studio_artifact": {"type": "docs", "artifact_id": "ST-nope",
                                                                                            "patch": [{"op": "replace", "path": "/title", "value": "x"}]}})
      and refused({"message": "x", "studio_artifact": {"type": "poster"}}))

# translation through the fast tier: the model call is stubbed, the routing is real
SEEN = []


def fake_complete(prov, system, user):
    SEEN.append((prov.kind, prov.model, system))
    return "Übersetzt: " + user


os.environ.update({"CLOUD_BEDROCK_ENABLED": "true", "BEDROCK_MODEL_ID": "example-standard", "BEDROCK_MODEL_ID_LIGHT": "example-light",
                   "BEDROCK_MODEL_ID_HEAVY": "example-heavy"})
semantic_router._bedrock_ready = lambda: True
personalize._complete = fake_complete
import backend.aios.llm_loop as llm_loop  # noqa: E402

llm_loop._bedrock = lambda: llm_loop.Provider("bedrock", "example-standard", "bedrock:test", [])
text, info = personalize.translate("The ICD is at revision C [m365:d:i1].", "de")
check("(a) translation runs on the fast (light) tier and keeps citations", info["status"] == "translated" and info["tier"] == "light"
      and SEEN[-1][1] == "example-light" and "[m365:d:i1]" in text)
personalize._complete = lambda p, s, u: "Übersetzt ohne Zitat"
text2, info2 = personalize.translate("The ICD is at revision C [m365:d:i1].", "de")
check("(a) a translation that drops a citation is thrown away", info2["status"] == "unavailable" and text2.endswith("[m365:d:i1]."))
personalize._complete = fake_complete
d = semantic_router.route("ITAR controlled thermal data", task="translate", latency_budget_ms=800)
check("(a) restricted text is never sent to the cloud tier for translation", d.provider != "bedrock")
r = chat("alice", {"message": "show my teams messages this week", "session_id": "tr1", "target_language": "de"})
check("(a) target_language translates the reply", r.get("translation", {}).get("status") == "translated" and r["answer"].startswith("Übersetzt")
      and r["envelope"]["target_language"] == "de")
check("(a) Entra profile language applies when nothing else is set", personalize.profile(B)["language"] == "fr-FR"
      and personalize.profile(B)["language_from"] == "your Microsoft profile")
chat("bob", {"message": "please reply in German", "session_id": "tr2"})
check("(a) a stated preference overrides the profile language", personalize.profile(B)["language"] == "de")
check("(a) English needs no translation", personalize.translate("hello", "en-GB")[1]["status"] == "not_needed")
os.environ.update({"CLOUD_BEDROCK_ENABLED": "false", "BEDROCK_MODEL_ID": "", "BEDROCK_MODEL_ID_LIGHT": "", "BEDROCK_MODEL_ID_HEAVY": ""})
semantic_router._bedrock_ready = lambda: False

# ---------------------------------------------------------------- (b) Studio grounded in live data
r = chat("alice", {"message": "make a dashboard of my open github issues", "session_id": "st1"})
art = r.get("studio_artifact") or {}
check("(b) a dashboard is generated", art.get("type") == "dashboard" and art.get("version") == 1 and (r.get("agent_trace") or {})
      .get("kernel", {}).get("domain") == "studio_builder")
rows = (art.get("spec") or {}).get("table", {}).get("rows", [])
check("(b) every row comes from the live tool result", len(rows) == len(ISSUES) and {x[0] for x in rows} == {i["title"] for i in ISSUES}
      and art["spec"]["tiles"][0] == {"label": "Total", "value": len(ISSUES)})
check("(b) grounding points at the tool call that read it", all(g["tool"] == "github.list_issues" for g in art["grounding"]))
check("(b) response envelope names the artifact", r["envelope"]["studio_artifact"]["artifact_id"] == art["artifact_id"])
aid = art["artifact_id"]
r2 = chat("alice", {"message": "rename it to Sprint board", "session_id": "st1"})
check("(b) chat edit makes version 2", (r2.get("studio_artifact") or {}).get("version") == 2 and r2["studio_artifact"]["title"] == "Sprint board"
      and r2["studio_artifact"]["changes"] == [{"op": "replace", "path": "/title", "value": "Sprint board"}])
r3 = chat("alice", {"message": "drop the risky tile", "session_id": "st1",
                    "studio_artifact": {"type": "dashboard", "artifact_id": aid, "base_version": 2,
                                        "patch": [{"op": "remove", "path": "/tiles/1"}]}})
check("(b) a direct Studio edit is a new version with its diff", (r3.get("studio_artifact") or {}).get("version") == 3
      and r3["studio_artifact"]["author"] == "human" and r3["studio_artifact"]["changes"][0]["op"] in ("remove", "replace"))
r4 = chat("alice", {"message": "x", "session_id": "st1", "studio_artifact": {"type": "dashboard", "artifact_id": aid, "base_version": 2,
                                                                            "patch": [{"op": "replace", "path": "/title", "value": "Old"}]}})
check("(b) an edit on a stale version is refused", "changed since version 2" in r4["answer"] and studio.get(A, aid)["version"] == 3)
try:
    studio.patch(A, aid, [{"op": "remove", "path": "/tiles"}])
    check("(b) a patch can't break the artifact's structure", False)
except studio.StudioError:
    check("(b) a patch can't break the artifact's structure", True)
ISSUES.append({**ISSUES[0], "number": 99, "title": "Antenna hinge torque"})
r5 = chat("alice", {"message": "refresh it with the latest data", "session_id": "st1"})
check("(b) refresh re-reads the app and saves only the differences", (r5.get("studio_artifact") or {}).get("version") == 4
      and any("Antenna hinge torque" in json.dumps(c) for c in r5["studio_artifact"]["changes"]))
check("(b) earlier versions stay readable", studio.get(A, aid, 1)["spec"]["title"] != "Sprint board"
      and studio.version_diff(A, aid, 1, 2) == [{"op": "replace", "path": "/title", "value": "Sprint board"}])
name, mime, data = studio.export(A, aid, "html")
check("(b) HTML export escapes live text", b"<b>3</b>" not in data and b"&lt;b&gt;3&lt;/b&gt;" in data and mime == "text/html")
name, mime, data = studio.export(A, aid, "csv")
check("(b) CSV export of the dashboard", data.decode().splitlines()[0] == "Item,Type,Detail,Source" and len(data.decode().splitlines()) == len(ISSUES) + 1)
try:
    studio.get(B, aid)
    check("(b) another person can't open the artifact", False)
except studio.StudioError:
    check("(b) another person can't open the artifact", True)
rb = chat("bob", {"message": "x", "session_id": "b1", "studio_artifact": {"type": "dashboard", "artifact_id": aid,
                                                                          "patch": [{"op": "replace", "path": "/title", "value": "Mine"}]}})
check("(b) another person can't edit it", "Unknown Studio artifact" in rb["answer"] and studio.get(A, aid)["title"] != "Mine")
chat("alice", {"message": "show my teams messages this week", "session_id": "st2"})
r6 = chat("alice", {"message": "make slides from this", "session_id": "st2"})
sl = r6.get("studio_artifact") or {}
check("(b) slides from what this conversation already read", sl.get("type") == "slides"
      and any("Rover Ops" in b for s in sl["spec"]["slides"] for b in s["bullets"]))
r7 = chat("alice", {"message": "make a doc of this", "session_id": "st-empty"})
check("(b) with nothing to build from, it asks instead of inventing", not r7.get("studio_artifact") and "build it from" in r7["answer"])

# ---------------------------------------------------------------- (c) Teams Adaptive Card for a paused approval
rw = chat("alice", {"message": "@GitHub create an issue titled Wheel test slipped with the body Moved to Friday", "session_id": "w1"})
pending = rw["envelope"]["pending_approval"]
from backend.aios.kernel import review  # noqa: E402

aid_w = pending["approval_id"]
check("(c) the change is paused at the review interrupt", pending["steps"] == ["Inspect Diff", "Approve & Commit"]
      and review.waiting(aid_w) is not None and not COMMITS)
card = teams_cards.approval_card(gate._public(gate._row(aid_w)), A.oid)
acts = [(a.get("verb"), a["title"]) for a in card["actions"] if a["type"] == "Action.Execute"]
check("(c) the card is Adaptive Card 1.5 with only Inspect Diff first", card["version"] == "1.5" and acts == [("inspect", "Inspect Diff")]
      and json.loads(json.dumps(card)) == card)
check("(c) only the requester gets the actionable card", card["refresh"]["userIds"] == [A.oid])
check("(c) card text is plain (no internal jargon)", "gate" not in json.dumps(card).lower() and "Repository: example-org/rover" in json.dumps(card))


def invoke(oid, verb, data=None):
    return teams_cards.handle_invoke({"name": "adaptiveCard/action", "from": {"aadObjectId": oid},
                                      "value": {"action": {"type": "Action.Execute", "verb": verb, "data": {"approval_id": aid_w, **(data or {})}}}},
                                     oid)


ro = invoke(B.oid, "approve", {"idem_key": "x", "diff_hash": "y"})
check("(c) someone else pressing the card gets a read-only view and nothing runs", "Only the person who asked" in json.dumps(ro)
      and gate._row(aid_w)["status"] == "staged" and not COMMITS)
early = invoke(A.oid, "approve", {"idem_key": "x", "diff_hash": "y"})
check("(c) Approve before Inspect is refused", early["type"].endswith("message") and not COMMITS)
ins = invoke(A.oid, "inspect")
icard = ins["value"]
appr = next(a for a in icard["actions"] if a.get("verb") == "approve")
check("(c) Inspect Diff shows the diff and then offers Approve & Commit", "+ title: Wheel test slipped" in json.dumps(icard)
      and appr["title"] == "Approve & Commit" and appr["data"]["diff_hash"] and appr["data"]["idem_key"])
spoof = teams_cards.handle_invoke({"name": "adaptiveCard/action", "from": {"aadObjectId": A.oid},
                                   "value": {"action": {"verb": "approve", "data": appr["data"]}}}, B.oid)
check("(c) a caller id that doesn't match the verified one is refused", "couldn't be verified" in json.dumps(spoof) and not COMMITS)
done = invoke(A.oid, "approve", appr["data"])
check("(c) Approve & Commit commits exactly once", "Approved and committed" in json.dumps(done) and len(COMMITS) == 1
      and review.waiting(aid_w) is None)
again = invoke(A.oid, "approve", appr["data"])
check("(c) pressing it again doesn't commit twice", len(COMMITS) == 1)
try:
    teams_cards.verify_bot_request("Bearer x.y.z")
    check("(c) the Teams endpoint refuses when the bot isn't set up", False)
except PermissionError:
    check("(c) the Teams endpoint refuses when the bot isn't set up", True)
try:
    from cryptography.hazmat.primitives import hashes  # noqa: E402
    from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402
    HAVE_CRYPTO = True
except ImportError:
    HAVE_CRYPTO = False
    print("SKIP signed-token checks: the cryptography package isn't installed here (it is in the backend image)")

if HAVE_CRYPTO:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nums = key.public_key().public_numbers()
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    jwk = {"kid": "k1", "n": b64(nums.n.to_bytes(256, "big")), "e": b64(nums.e.to_bytes(3, "big"))}
    os.environ["TEAMS_BOT_APP_ID"] = str(uuid.uuid4())


    def token(claims, k=key):
        h, p = b64(json.dumps({"alg": "RS256", "kid": "k1"}).encode()), b64(json.dumps(claims).encode())
        return "Bearer " + h + "." + p + "." + b64(k.sign(f"{h}.{p}".encode(), padding.PKCS1v15(), hashes.SHA256()))


    good = {"iss": "https://api.botframework.com", "aud": os.environ["TEAMS_BOT_APP_ID"], "nbf": time.time() - 10, "exp": time.time() + 600}


    def verifies(tok):
        try:
            teams_cards.verify_bot_request(tok, keys={"k1": jwk})
            return True
        except PermissionError:
            return False


    check("(c) a signed Bot Framework request for our bot verifies", verifies(token(good)))
    check("(c) wrong audience, expired or forged requests are refused", not verifies(token({**good, "aud": str(uuid.uuid4())}))
          and not verifies(token({**good, "exp": time.time() - 900})) and not verifies(token(good, rsa.generate_private_key(public_exponent=65537, key_size=2048))))
os.environ["TEAMS_BOT_APP_ID"] = ""
sc = teams_cards.studio_card(studio.get(A, aid))
check("(c) Studio summary card", sc["body"][0]["text"] == studio.get(A, aid)["title"] and sc["version"] == "1.5")
nc = teams_cards.notification_card({"title": "PR #41 review requested", "source": "GitHub", "when": "now", "url": "javascript:alert(1)"})
check("(c) notification card never links to unsafe URLs", "actions" not in nc)
sys.path.insert(0, str(ROOT / "scripts"))
import package_teams_app  # noqa: E402

try:
    package_teams_app.values({})
    check("(c) Teams package needs its ids from the environment", False)
except SystemExit as e:
    check("(c) Teams package needs its ids from the environment", "TEAMS_APP_ID" in str(e))
m = package_teams_app.manifest(package_teams_app.values({"TEAMS_APP_ID": str(uuid.uuid4()), "TEAMS_BOT_APP_ID": str(uuid.uuid4()),
                                                         "MICROSOFT_CLIENT_ID": str(uuid.uuid4()), "PUBLIC_APP_URL": "https://cosmo.example.test",
                                                         "TEAMS_DEVELOPER_NAME": "Example"}))
check("(c) manifest fills every value", m["bots"][0]["scopes"] == ["personal", "team", "groupChat"] and m["validDomains"] == ["cosmo.example.test"])

# ---------------------------------------------------------------- (d) no speech playback; clean Sources
fe = "\n".join(p.read_text("utf-8") for p in (ROOT / "frontend" / "src").rglob("*.ts*"))
check("(d) the UI has no speech synthesis or audio playback", not re.search(r"speechSynthesis|SpeechSynthesisUtterance|new\s+Audio\s*\(|<audio\b|"
                                                                            r"\.play\(\)|SpeakerIcon|VolumeIcon|text-to-speech|\btts\b", fe, re.I))
check("(d) the mic input is still there", re.search(r"getUserMedia|SpeechRecognition|MediaRecorder", fe) is not None)
allres = [r, r2, r3, r5, r6, r7, rw]
check("(d) no response carries an audio field", all(not any(k in x for k in envelope.AUDIO_KEYS) for x in allres))
check("(d) Studio, Teams and memory never fill Sources", all(not x.get("source_cards") and not x.get("sources") for x in (r, r2, r3, r5, r6, r7)))
check("(d) no internal jargon in replies", all("gate" not in str(x.get("answer", "")).lower() for x in allres))
import ast  # noqa: E402

lits = [n.value for n in ast.walk(ast.parse((ROOT / "backend/aios/protocol/teams_cards.py").read_text("utf-8")))
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and not n.value.startswith(("Microsoft Teams Adaptive", "An adaptiveCard"))]
check("(d) no jargon in Studio or card labels", not re.search(r"\bgate\b", (ROOT / "frontend/src/components/StudioPane.tsx").read_text("utf-8"), re.I)
      and not any(re.search(r"\bgate\b", x, re.I) for x in lits))
src = "\n".join(p.read_text("utf-8") for d in ("backend/aios/protocol", "backend/aios/studio") for p in (ROOT / d).glob("*.py"))
check("no hardcoded people, emails or ids", "example.test" not in src and "@cosmochute" not in src
      and not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", src))

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
