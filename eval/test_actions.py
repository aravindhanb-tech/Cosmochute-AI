"""Actions by name: send a Teams message, send / share a file, upload a file from chat and give people access, book a
meeting (checking free time first, and sending a Teams note in the same approval); short names and near spellings;
ended meetings shown as the past. Fake Microsoft Graph, synthetic example.test people, no network, no model.
Run: python eval/test_actions.py"""

import base64
import datetime as dt
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="actions-"))
ACCOUNT = "tester@example.test"
OID, TID = str(uuid.uuid4()), str(uuid.uuid4())
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "actions", "MICROSOFT_ALLOWED_ACCOUNTS": ACCOUNT,
                   "LOCAL_MODEL_ENDPOINT": "", "COSMO_MODEL_ENDPOINT": "", "CLOUD_BEDROCK_ENABLED": "false",
                   "COSMO_LLM_MODE": "deterministic"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "actions.db"

from backend.aios import agent, gate, identity, teams_send as TS, untrusted, waypoint_docs as WD  # noqa: E402
from backend.aios.gate import GateDenied  # noqa: E402
from backend.connectors import m365_client, ms_oauth  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR = "me"
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                        "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
pr = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=TID, upn=ACCOUNT, groups=[], profile={})
identity.resolve_principal = lambda actor_id, **kw: pr

NOW = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
MEMBERS = [{"userId": OID, "displayName": "Me Tester", "email": ACCOUNT},
           {"userId": "u2", "displayName": "Avery Example", "email": "avery@example.test"},
           {"userId": "u3", "displayName": "Riley Sample", "email": "riley@example.test"},
           {"userId": "u4", "displayName": "Rileyna Other", "email": "rileyna@example.test"},
           {"userId": "u5", "displayName": "Janvi Patel", "email": "janvi@example.test"}]
CHATS = [{"id": "g1", "chatType": "group", "topic": "Rover Ops", "members": MEMBERS}]
SCOPES = ["Calendars.ReadWrite", "Chat.ReadWrite", "Chat.Create", "ChatMessage.Send", "Files.ReadWrite.All", "User.Read"]
ST = {"scopes": list(SCOPES), "calls": [], "posts": []}
FILES = [{"id": "f1", "name": "Rover Test Plan.docx", "webUrl": "https://sp.example.test/Rover%20Test%20Plan.docx",
          "parentReference": {"driveId": "d1"}, "file": {}, "eTag": '"{11111111-2222-3333-4444-555555555555},3"'},
         {"id": "f2", "name": "NASA Systems Engineering Handbook.pdf", "webUrl": "https://sp.example.test/nasa.pdf",
          "parentReference": {"driveId": "d1"}, "file": {}, "eTag": '"{aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee},1"'},
         {"id": "f3", "name": "Rover Design Notes.docx", "webUrl": "https://sp.example.test/notes.docx",
          "parentReference": {"driveId": "d1"}, "file": {}, "eTag": '"{99999999-2222-3333-4444-555555555555},1"'}]


def fake_graph(actor, method, path, body=None, write=False, raw=None, **kw):
    ms_oauth._check_path(method, path, write=write)            # the real write allow-list still applies
    bare = path.split("?")[0]
    ST["calls"].append((method, bare))
    if bare == "/me/chats":
        return {"value": CHATS}
    if bare.startswith("/chats/") and bare.endswith("/members"):
        return {"value": MEMBERS}
    if bare == "/me/calendarView":
        return {"value": []}
    if method == "POST" and bare == "/search/query":
        qs = body["requests"][0]["query"]["queryString"].lower()
        hits = [{"resource": f, "summary": ""} for f in FILES if any(w in f["name"].lower() for w in qs.replace("filetype:pdf", "").split())]
        return {"value": [{"hitsContainers": [{"hits": hits}]}]}
    if method == "GET" and bare.startswith("/drives/d1/items/"):
        return next(f for f in FILES if f["id"] == bare.rsplit("/", 1)[-1])
    if method == "POST" and bare == "/me/calendar/getSchedule":
        busy = []
        if ST.get("busy_today"):
            end_today = NOW.replace(hour=23, minute=59)
            busy = [{"status": "busy", "start": {"dateTime": NOW.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"},
                     "end": {"dateTime": end_today.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"}}]
        return {"value": [{"scheduleId": e, "scheduleItems": busy, "workingHours": {
            "daysOfWeek": ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],
            "startTime": "00:00:00.0000000", "endTime": "23:59:00.0000000", "timeZone": {"name": "UTC"}}} for e in body["schedules"]]}
    if method == "POST" and bare == "/me/events":
        ST["posts"].append(("event", body))
        return {"id": "ev1", "subject": body["subject"], "webLink": "https://outlook.example.test/ev1",
                "onlineMeeting": {"joinUrl": "https://teams.example.test/j/ev1"}}
    if method == "POST" and bare == "/chats":
        who = body["members"][1]["user@odata.bind"]
        ST["posts"].append(("chat", who))
        return {"id": "19:" + who.split("'")[1].split("@")[0] + "@unq.gbl.spaces", "webUrl": "https://teams.example.test/c"}
    if method == "POST" and bare.startswith("/chats/") and bare.endswith("/messages"):
        ST["posts"].append(("message", bare, body))
        return {"id": "msg1", "webUrl": "https://teams.example.test/m"}
    if method == "POST" and bare.endswith("/invite"):
        ST["posts"].append(("invite", bare, body))
        return {"value": []}
    if method == "PUT" and bare.startswith("/me/drive/root:/Cosmo%20uploads/"):
        ST["posts"].append(("upload", bare, len(raw or b"")))
        return {"id": "up1", "name": "Wheel Loads.pdf", "webUrl": "https://sp.example.test/up1",
                "parentReference": {"driveId": "d9"}, "eTag": '"{12121212-3434-5656-7878-909090909090},1"'}
    raise ms_oauth.GraphError(404, "NotFound", path)


ms_oauth.graph = fake_graph
m365_client.graph = fake_graph
ms_oauth.is_connected = lambda actor: True
ms_oauth.token_scopes = lambda actor: {"scopes": list(ST["scopes"]), "source": "access token scp claim"}
m365_client._authorize = lambda *a, **k: None
m365_client._need = lambda *a, **k: None


def staged(q):
    return gate.invoke(ACTOR, q[0], dict(q[1]), provenance=untrusted.USER_INTENT, principal=pr)


LAST = {}


def approve(st):
    a = st["approval"]
    ins = gate.inspect(ACTOR, a["approval_id"])
    LAST.update(id=a["approval_id"], idem=ins.get("idem_key") or a.get("idem_key"), hash=ins["diff_hash"])
    return gate.approve_and_commit(ACTOR, a["approval_id"], LAST["idem"], LAST["hash"])


def plan(q):
    return [(s.tool, s.args) for s in agent.plan(q)[0]]


# ---------------------------------------------------------------- 1. the planner understands the action (by meaning)
CASES = [("send a message to riley saying the wheel test passed", "teams.send_message", {"to": ["Riley"], "text": "The wheel test passed"}),
         ("message avery on teams that I will be late", "teams.send_message", {"to": ["Avery"], "text": "I will be late"}),
         ("tell janvi the review moved to friday", "teams.send_message", {"to": ["Janvi"]}),
         ("ping Avery Example and ask if the parts arrived", "teams.send_message", {"to": ["Avery Example"]}),
         ("send the rover test plan to riley", "teams.send_message", {"to": ["Riley"], "files": ["rover test plan"]}),
         ("share the NASA handbook with avery", "teams.send_message", {"to": ["Avery"], "files": ["NASA handbook"]}),
         ("upload this to sharepoint and give avery access", "sharepoint.upload_share", {"share_with": ["Avery"]})]
for q, tool, want in CASES:
    got = plan(q)
    ok = bool(got) and got[0][0] == tool and all(got[0][1].get(k) == v for k, v in want.items())
    check(f"plan: “{q}” -> {tool} {want}", ok)
got = plan("check janvi free hours today and book a meeting with her to discuss the Rover design and send the message also")
check("plan: free hours, then one booking about the Rover design with a Teams note, attendee from the name (not 'her')",
      [t for t, _ in got] == ["calendar.free_busy", "calendar.book_meeting"]
      and got[1][1]["attendees"] == ["Janvi"] and got[1][1]["subject"] == "Rover design" and got[1][1].get("notify_chat"))
check("plan: reading messages stays a read, with a lower-case short name kept",
      plan("show my messages from riley") == [("teams.messages", {"days": 7, "person": "Riley"})])
check("plan: a time word after 'from' is not a name", "person" not in plan("show my messages from yesterday")[0][1])
check("plan: the model can't send on its own (provenance comes from the person's words)",
      agent.user_asked_for("teams.send_message", "send a message to riley saying hi")
      and not agent.user_asked_for("teams.send_message", "what did riley say about the wheels?"))

# ---------------------------------------------------------------- 2. names: short names, near spellings, ambiguity
st = staged(("teams.send_message", {"to": ["avery"], "text": "Wheel test passed"}))
check("send: a lower-case first name resolves to one person; staged, nothing sent yet",
      st["status"] == "approval_required" and "avery@example.test" in str(st["approval"]["summary"]) and not ST["posts"])
st2 = staged(("teams.send_message", {"to": ["Riley"], "text": "hi"}))
check("send: a first name that exactly matches one person wins over a longer name (Riley, not Rileyna)",
      st2["status"] == "approval_required" and "riley@example.test" in str(st2["approval"]["summary"])
      and "rileyna" not in str(st2["approval"]["summary"]))
st3 = staged(("teams.send_message", {"to": ["Janavi"], "text": "hi"}))
check("send: a near spelling (Janavi) finds Janvi Patel", st3["status"] == "approval_required" and "janvi@example.test" in str(st3["approval"]["summary"]))
st4 = staged(("teams.send_message", {"to": ["Ril"], "text": "hi"}))
check("send: a name that fits two people is blocked with both listed",
      st4["status"] == "blocked" and "riley@example.test" in st4["approval"]["blocked"] and "rileyna@example.test" in st4["approval"]["blocked"])

# ---------------------------------------------------------------- 3. approval sends exactly that message
try:
    gate.invoke(ACTOR, "teams.send_message", {"to": ["Avery"], "text": "x"}, provenance=untrusted.MODEL, principal=pr)
    refused = False
except GateDenied:
    refused = True
check("send: a send the person didn't ask for is refused", refused)
done = approve(st)
msgs = [p for p in ST["posts"] if p[0] == "message"]
check("send: after approval, one 1:1 chat with Avery and one message with the text",
      ("chat", "https://graph.microsoft.com/v1.0/users('avery@example.test')") in ST["posts"] and len(msgs) == 1
      and "Wheel test passed" in msgs[0][2]["body"]["content"])
again = gate.approve_and_commit(ACTOR, LAST["id"], LAST["idem"], LAST["hash"])
check("send: approving twice doesn't send twice", again.get("deduplicated") and len([p for p in ST["posts"] if p[0] == "message"]) == 1)

# ---------------------------------------------------------------- 4. a file by name, attached as a Teams file card, access given
ST["posts"].clear()
st = staged(("teams.send_message", {"to": ["Riley"], "files": ["rover test plan"]}))
check("file: “rover test plan” resolves to Rover Test Plan.docx (not the design notes)",
      st["status"] == "approval_required" and "Rover Test Plan.docx" in str(st["approval"]["summary"]))
approve(st)
m = next(p for p in ST["posts"] if p[0] == "message")
inv = next((p for p in ST["posts"] if p[0] == "invite"), None)
check("file: sent as a Teams file card (reference attachment) to the file's own link",
      m[2]["attachments"] and m[2]["attachments"][0]["contentType"] == "reference"
      and m[2]["attachments"][0]["contentUrl"].endswith("Rover%20Test%20Plan.docx") and "<attachment id=" in m[2]["body"]["content"])
check("file: read access given to Riley only", inv and inv[2]["roles"] == ["read"] and inv[2]["recipients"] == [{"email": "riley@example.test"}])
st = staged(("teams.send_message", {"to": ["Riley"], "files": ["rover"]}))
check("file: a vague name that fits two files is blocked, the wrong document is never sent",
      st["status"] == "blocked" and "Rover Test Plan.docx" in st["approval"]["blocked"] and "Rover Design Notes.docx" in st["approval"]["blocked"])

# ---------------------------------------------------------------- 5. upload from chat to OneDrive and give access
ST["posts"].clear()
pdf = base64.b64encode(b"%PDF-1.4 wheel loads").decode()
up = WD.stage("Wheel Loads.pdf", pdf)
st = staged(("sharepoint.upload_share", {"uploads": [up], "share_with": ["avery"]}))
check("upload: staged with file, OneDrive folder and who gets access; nothing uploaded yet",
      st["status"] == "approval_required" and "Wheel Loads.pdf" in str(st["approval"]["summary"])
      and "avery@example.test" in str(st["approval"]["summary"]) and not ST["posts"])
approve(st)
kinds = [p[0] for p in ST["posts"]]
check("upload: after approval, uploaded to OneDrive › Cosmo uploads, access for Avery, and a Teams message with the file",
      kinds[:1] == ["upload"] and "invite" in kinds and "message" in kinds
      and next(p for p in ST["posts"] if p[0] == "invite")[2]["recipients"] == [{"email": "avery@example.test"}])

# ---------------------------------------------------------------- 6. book after checking free time, with the Teams note
ST["posts"].clear()
st = staged(("calendar.book_meeting", {"attendees": ["Janvi"], "day": "today", "duration": 30, "online": True,
                                       "subject": "Rover design", "notify_chat": True, "tz_offset_min": 0}))
summ = dict((k, v) for k, v in st["approval"]["summary"]) if st["status"] == "approval_required" else {}
check("book: no time given -> the first free slot today, and the Teams message is shown in the same approval",
      st["status"] == "approval_required" and "Janvi" in summ.get("Teams message", "") and "Rover design" in summ.get("Teams message", ""))
approve(st)
kinds = [p[0] for p in ST["posts"]]
check("book: approval books the meeting, then messages Janvi in Teams", kinds[:1] == ["event"] and "message" in kinds)

ST["busy_today"] = True
st = staged(("calendar.book_meeting", {"attendees": ["Janvi"], "day": "today", "duration": 30, "subject": "Rover design",
                                       "tz_offset_min": 0}))
w = " ".join(st["approval"].get("warnings") or []) if st["status"] == "approval_required" else str(st)
check("book: nothing left today -> the next slot everyone has free, said plainly (not a dead end)",
      st["status"] == "approval_required" and "next slot everyone has free" in w)
ST["busy_today"] = False

# ---------------------------------------------------------------- 7. permissions missing -> named, nothing sent
ST["scopes"] = ["Calendars.Read", "Chat.Read", "User.Read"]
st = staged(("teams.send_message", {"to": ["Avery"], "text": "hi"}))
check("no permission: the send is blocked and names ChatMessage.Send", st["status"] in ("blocked", "denied") and "ChatMessage.Send" in str(st))
ST["scopes"] = list(SCOPES)

# ---------------------------------------------------------------- 8. transport: only these writes, only when approved
blocked = lambda m, p, **k: (lambda: (ms_oauth._check_path(m, p, **k), False)[1])  # noqa: E731


def is_blocked(m, p, **k):
    try:
        ms_oauth._check_path(m, p, **k)
    except PermissionError:
        return True
    return False


check("transport: chat writes only as an approved action", is_blocked("POST", "/chats") and not is_blocked("POST", "/chats", write=True)
      and is_blocked("POST", "/chats/x/messages") and not is_blocked("POST", "/chats/x/messages", write=True))
check("transport: still never someone else's mail, or deleting a chat", is_blocked("POST", "/users/u2/sendMail", write=True)
      and is_blocked("DELETE", "/chats/x", write=True) and is_blocked("PATCH", "/chats/x/messages/1", write=True))
check("transport: uploads only into your own Cosmo uploads folder",
      not is_blocked("PUT", "/me/drive/root:/Cosmo%20uploads/a.pdf:/content", write=True)
      and is_blocked("PUT", "/me/drive/root:/Documents/a.pdf:/content", write=True) and is_blocked("PUT", "/drives/x/items/y/content", write=True))

# ---------------------------------------------------------------- 9. a meeting that ended is the past
comp = agent.Composer(q="what meetings do I have today", tz_offset_min=0, me=ACCOUNT)
ev = lambda subj, s, e: {"subject": subj, "start": (NOW + dt.timedelta(minutes=s)).isoformat(), "end": (NOW + dt.timedelta(minutes=e)).isoformat(),  # noqa: E731
                         "teams_meeting": True, "online": True, "web_link": "", "join_url": "", "you_organized": False,
                         "organizer": {"name": "Avery Example", "email": "avery@example.test"}, "attendees": [], "cancelled": False}
comp.meetings({"meetings": [ev("Morning sync", -180, -150), ev("Design review", -10, 20), ev("Rover planning", 60, 90)],
               "window": "today"})
txt = "\n".join(comp.sections)
check("ended: today's list puts what's happening now first, then what's ahead, and the ended meeting last under 'Ended'",
      txt.index("Happening now") < txt.index("Design review") < txt.index("Still ahead") < txt.index("Rover planning")
      < txt.index("Ended") < txt.index("Morning sync"))
comp = agent.Composer(q="what's my next meeting", tz_offset_min=0, me=ACCOUNT)
comp.meetings({"meetings": [ev("Morning sync", -180, -150), ev("Rover planning", 60, 90)],
               "window": "today"})
txt = "\n".join(comp.sections)
check("ended: 'next meeting' never shows one that already ended", "Rover planning" in txt and "Morning sync" not in txt)

# ---------------------------------------------------------------- 10. procedural memory learns only from good turns
import json  # noqa: E402

from backend.aios import session_state  # noqa: E402
from backend.aios.cosmo_native import data as cn_data  # noqa: E402

row = lambda k, q, tools, ok=0: {"state_key": k, "intent": q, "exit_code": ok, "citations_ok": 1,  # noqa: E731
                                 "decision_json": json.dumps({"calls": [{"tool": t} for t in tools]})}
session_state.turns = lambda limit=5000: [
    row("s1", "who messaged me on teams", ["teams.messages"]),                       # right: learned
    row("s2", "who messaged me on teams", ["sharepoint.ask"]),                       # misroute: never learned
    row("s3", "what meetings do I have today", ["calendar.meetings"]),
    row("s4", "show my approvals list", ["gitlab.list_mrs"]), row("s4", "show my approval list please", ["approvals.pending"]),
]
learned = [(q, sorted(t)) for q, _, t in cn_data.from_turns()]
check("memory: a turn that answered from the right app is learned (stored JSON decisions are read)",
      ("who messaged me on teams", ["teams.messages"]) in learned and ("what meetings do I have today", ["calendar.meetings"]) in learned)
check("memory: a misrouted turn (Teams question answered from SharePoint) is never learned",
      ("who messaged me on teams", ["sharepoint.ask"]) not in learned)
check("memory: a turn the person immediately rephrased is not learned", not any(t == ["gitlab.list_mrs"] for _, t in learned))

from backend.aios.agent import _meeting_clock  # noqa: E402

check("meetings: 'my 11am meeting' / 'meeting at 16:00' name one time; 'my 2 meetings' is a count",
      _meeting_clock("cancel my 11am meeting") == "11:00" and _meeting_clock("meeting at 16:00") == "16:00"
      and _meeting_clock("the meeting at 4:30 pm") == "16:30" and _meeting_clock("do i have 2 meetings today") == "")

from backend.aios import agent as _ag  # noqa: E402

_det = [_ag.Step("calendar.get_meeting_details", {"event_id": "E1"}, "follow-up")]
check("follow-up: 'did I attend <meeting in view>' checks attendance instead of reopening the meeting",
      _ag.planner_overrides("did i attend the JG <> AB Catchup meeting", _det))
check("follow-up: 'explain the JG <> AB Catchup meeting' / 'tell me more about it' still reopen the meeting in view",
      not _ag.planner_overrides("explain the JG <> AB Catchup meeting", _det) and not _ag.planner_overrides("tell me more about it", _det))
_p = [(s_.tool, s_.args) for s_ in _ag.plan("did i attend the meeting with janhavi yesterday")[0]]
check("meetings: 'the meeting with janhavi yesterday' keeps the person and the day",
      bool(_p and _p[0][1].get("person", "").lower() == "janhavi" and _p[0][1].get("start")))

# ---------------------------------------------------------------- 11. procedural memory replays only what it may
from types import SimpleNamespace  # noqa: E402

from backend.aios.procedural_memory import ops as pm_ops, scrub as pm_scrub  # noqa: E402

_c, _sl = pm_scrub.split_args({"event_id": "AAMkAGIzZTU1NmRl-very-long-event-id-0001", "when": "past", "attendance": True})
check("memory: an event id is never stored as a fixed value (it is a per-question slot); 'attendance' is kept",
      "event_id" not in _c and "event_id" in _sl and _c.get("attendance") is True)
_proc = SimpleNamespace(stage="exact", steps=[
    {"target": "calendar:meeting_details", "tool": "calendar.get_meeting_details", "const_args": {}, "slots": {}},
    {"target": "teams:send", "tool": "teams.send_message", "const_args": {}, "slots": {}}])
import backend.aios.procedural_memory.targets as pm_targets  # noqa: E402
_orig_resolve = pm_targets.resolve
pm_targets.resolve = lambda st: (st["tool"], "declared")
_steps, _gaps, _used = pm_ops.replay_steps(_proc, [_ag.Step("calendar.meetings", {"attendance": True}, "planned")], False, _ag.Step)
pm_targets.resolve = _orig_resolve
check("memory: a remembered 'open meeting X' without X, or any write, is never added to this turn's plan",
      [x.tool for x in _steps] == ["calendar.meetings"] and _steps[0].args.get("attendance") and _used == 0)

# ---------------------------------------------------------------- 12. the kernel sends actions to the agent that can do them
from backend.aios.kernel import supervisor as _sup  # noqa: E402

_k = _sup.classify("send a message to janhavi saying the rover wheel test report is ready", "all",
                   {"active_source": "documents"}, {})
check("kernel: a Teams send that shares words with documents goes to the Teams agent, even after a document turn",
      _k["domain"] == "m365_teams" and "teams.send_message" in [x["tool"] for x in _k["planned"]])

# ---------------------------------------------------------------- 13. which attached files can be uploaded or sent
import base64 as _b64  # noqa: E402

from backend.aios import waypoint_docs as _wd  # noqa: E402

_data = _b64.b64encode(b"synthetic note (example.test)").decode()


def _stage_ok(name: str, any_type: bool) -> bool:
    try:
        _wd.stage(name, _data, any_type=any_type)
        return True
    except ValueError:
        return False


check("attachments: a .txt or .png can be uploaded / sent; WayPoint still takes only PDF, Word and Excel",
      _stage_ok("notes.txt", True) and _stage_ok("photo.png", True) and not _stage_ok("notes.txt", False))
check("attachments: programs and scripts are never uploaded or sent",
      not any(_stage_ok(n, True) for n in ("setup.exe", "run.ps1", "a.bat", "x.js", "noextension")))

# ---------------------------------------------------------------- 14. several requests in one message, pronouns, "you"
def _plan(q):
    return [(x.tool, x.args) for x in _ag.plan(q)[0]]


_p1 = _plan("Book a meeting with Amit for after 30 mins. Send him a message on teams that he is not actually invited to the meeting")
check("two requests: one booking with Amit in 30 min whose approval also sends him the Teams note",
      len(_p1) == 1 and _p1[0][0] == "calendar.book_meeting" and _p1[0][1].get("attendees") == ["Amit"]
      and _p1[0][1].get("in_minutes") == 30 and _p1[0][1].get("duration") == 30 and _p1[0][1].get("notify_chat"))
check("a message to someone about themselves says 'you': 'You are not actually invited to the meeting'",
      _p1[0][1].get("notify_text") == "You are not actually invited to the meeting")
_p2 = _plan("book a meeting with janhavi in 1 hour and send her a message that she needs to bring the wheel report")
check("'in 1 hour' is when it starts, not how long it lasts; 'she needs' -> 'You need'",
      _p2[0][1].get("in_minutes") == 60 and _p2[0][1].get("duration") == 30
      and _p2[0][1].get("notify_text") == "You need to bring the wheel report")
check("'tell riley that amit said he is late' keeps 'he' (it is Amit)", _plan("tell riley that amit said he is late")[0][1]["text"]
      == "Amit said he is late")
_p3 = _plan("check janhavi free hours today and book a meeting with her to discuss the rover design and send the message also")
check("'her' after 'check janhavi free hours' is Janhavi; 'also' is never a name",
      [t for t, _ in _p3] == ["calendar.free_busy", "calendar.book_meeting"] and _p3[1][1]["attendees"] == ["Janhavi"])
from backend.aios import m365_people as _mp  # noqa: E402

_ok, _bad = _mp.resolve(None, ["him"], "me@example.test")
check("a lone 'him' is never matched to a person (no fuzzy 'him' -> 'Himanshu'): it asks who", not _ok and _bad[0]["name"] == "him")

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
