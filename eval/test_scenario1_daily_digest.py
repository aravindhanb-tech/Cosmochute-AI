"""Scenario 1: the morning brief (daily_ops_digest), on demand and on a schedule, with no model.

  1. the workflow joins today's meetings (full detail), the exact pending-approval count, failing GitLab merge requests
     and the WayPoint items they block; the Code Mode sandbox and the host path give the same result
  2. cards: DailyBriefBlock (counts + blocked ids), MeetingDetailBlock (RSVP, join link, agenda or the empty-agenda
     note), GitLabMRStatusBlock (failing only, with what each blocks); all valid against the exported schema
  3. Teams Adaptive Cards for each card, with a Join button for the Teams meeting
  4. chat: "Summarize today's brief and pending approvals" runs the workflow: no document search, no Sources, no
     "released document" refusal; the typed-in-a-hurry version reaches the same place (text cleaning)
  5. an app that isn't connected is skipped cleanly and named; nothing crashes
  6. the scheduler: schedule parsing, due time, one brief per person per local day, signed-out people skipped,
     the EventBridge handler, the workflow_alert on the person's own stream
  7. the text cleaner keeps file names, ids, quotes and titles as typed
  8. GitLab only: no GitHub tool runs anywhere in the brief

Synthetic example.test data, stubbed apps (no network), LLM calls off. Run: python eval/test_scenario1_daily_digest.py"""

import datetime as dt
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="digest-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "digest", "LOCAL_MODEL_ENDPOINT": "", "LOCAL_MODEL_ID": "",
                   "COSMO_MEMORY_MODE": "off", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "GITLAB_PROJECT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": "", "GITHUB_REPO": "", "COSMO_LLM_MODE": "deterministic",
                   "AURORA_PG_DSN": "", "COSMO_CHECKPOINT_DSN": "", "COSMO_CHECKPOINT": "", "COSMO_KERNEL": "on",
                   "BEDROCK_MODEL_ID": "", "BEDROCK_MODEL_ID_LIGHT": "", "BEDROCK_MODEL_ID_HEAVY": "", "COSMO_BEDROCK_MAX_TIER": "",
                   "COSMO_LOCAL_MODEL_HOSTS": "", "COSMO_DIGEST_SCHEDULE": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "digest.db"

import jsonschema  # noqa: E402

from backend.aios import capabilities, codemode, gate, identity, normalize, router  # noqa: E402
from backend.aios.codemode import workflows  # noqa: E402
from backend.aios.protocol import events, teams_adapter, ui_blocks as U  # noqa: E402
from backend.aios.response import synthesizer  # noqa: E402
from backend.aios.triggers import scheduler  # noqa: E402
from backend.connectors import ms_oauth  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR, OID = "me", str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[], profile={})
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
MS = {"calendar.meetings", "calendar.meeting_detail", "calendar.get_meeting_details", "teams.messages", "sharepoint.ask"}
GL = {"gitlab.list_mrs"}
WP = {"waypoint.requirement"}


def connect(ms=True, gl=True, wp=True):
    capabilities._microsoft = lambda a: set(MS) if ms else set()
    capabilities._github = lambda: set()
    capabilities._gitlab = lambda: set(GL) if gl else set()
    capabilities._waypoint = lambda: set(WP) if wp else set()
    capabilities._CACHE.clear()


connect()

# ---------------------------------------------------------------- synthetic apps
TODAY = dt.datetime.now(dt.timezone.utc).date().isoformat()
ORG = {"name": "Riley Example", "email": "riley@example.test"}
M1 = {"event_id": "AAMkExampleOne=", "ref": "m1", "subject": "Rover Ops Catchup", "start": f"{TODAY}T10:00:00", "end": f"{TODAY}T10:30:00",
      "tz": "UTC", "organizer": ORG, "online": True, "teams_meeting": True, "join_url": "https://teams.example.test/l/meetup-join/one",
      "web_link": "", "location": "Microsoft Teams Meeting", "cancelled": False, "agenda": "- Thermal test results\n- Next steps",
      "attendees": [{"name": "Riley Example", "email": "riley@example.test", "type": "required", "response": "organizer"},
                    {"name": "Avery Example", "email": "avery@example.test", "type": "required", "response": "accepted"},
                    {"name": "Jordan Example", "email": "jordan@example.test", "type": "required", "response": "tentative"},
                    {"name": "Casey Example", "email": "casey@example.test", "type": "optional", "response": "declined"},
                    {"name": "Tester", "email": "tester@example.test", "type": "required", "response": "no response"}]}
M2 = {**M1, "event_id": "AAMkExampleTwo=", "ref": "m2", "subject": "Design Review", "start": f"{TODAY}T14:00:00", "end": f"{TODAY}T15:00:00",
      "join_url": "", "teams_meeting": False, "online": False, "location": "Room 2", "agenda": "",
      "attendees": [{"name": "Avery Example", "email": "avery@example.test", "type": "required", "response": "accepted"}]}
M3 = {**M1, "event_id": "AAMkExampleCancelled=", "subject": "Cancelled sync", "cancelled": True}
CALLS = []


def h_meetings(ctx, a):
    CALLS.append(("calendar.meetings", dict(a)))
    return {"meetings": [M1, M2, M3], "window": "today", "missing": []}


def h_detail(ctx, a):
    CALLS.append(("calendar.meeting_detail", dict(a)))
    m = {x["event_id"]: x for x in (M1, M2)}.get(a.get("event_id"))
    rec = {k: v for k, v in (m or {}).items() if k != "agenda"}
    return {"meeting": rec or None, "agenda": (m or {}).get("agenda", ""), "attachments": [], "links": [], "related": [], "missing": []}


MRS = [{"provider": "gitlab", "number": 42, "title": "Thermal model update", "state": "open", "ci": "failed", "author": "dev1",
        "head_ref": "thermal", "base_ref": "main", "html_url": "https://gitlab.example.test/p/-/merge_requests/42",
        "merge_status": "cannot_be_merged", "linked_ids": ["REQ-101", "REQ-999"]},
       {"provider": "gitlab", "number": 43, "title": "Docs tidy", "state": "open", "ci": "success", "author": "dev2",
        "html_url": "https://gitlab.example.test/p/-/merge_requests/43", "linked_ids": ["REQ-102"]},
       {"provider": "gitlab", "number": 44, "title": "Power budget", "state": "open", "ci": "failed", "author": "dev3",
        "html_url": "https://gitlab.example.test/p/-/merge_requests/44", "linked_ids": []}]
REQS = {"REQ-101": {"req_id": "REQ-101", "title": "Radiator sizing", "status": "In review", "project": "Rover"}}


def h_mrs(ctx, a):
    CALLS.append(("gitlab.list_mrs", dict(a)))
    return {"configured": True, "items": [dict(m) for m in MRS]}


def h_req(ctx, a):
    CALLS.append(("waypoint.requirement", dict(a)))
    rid = str(a["req_id"]).upper()
    return {"req_id": rid, "requirement": REQS.get(rid), "impact": {}, "specs": []}


import dataclasses  # noqa: E402

for _name, _fn in {"calendar.meetings": h_meetings, "calendar.meeting_detail": h_detail, "gitlab.list_mrs": h_mrs,
                   "waypoint.requirement": h_req}.items():
    gate.REGISTRY[_name] = dataclasses.replace(gate.REGISTRY[_name], handler=_fn)
APPROVALS = [{"approval_id": f"APR-{i}", "tool": "gitlab.merge_mr", "title": f"Merge !{40 + i}", "target": "gitlab", "status": "staged",
              "created_at": "", "expires_in": 1800} for i in range(3)]
gate.pending = lambda actor: list(APPROVALS)

# ---------------------------------------------------------------- 1. the workflow
real_available = codemode.available
codemode.available = lambda: False
CALLS.clear()
host = workflows.run("daily_ops_digest", ACTOR, PR, {"tz_offset_min": 0})
host_calls = list(CALLS)
check("1. host path: reads today's calendar, every live meeting's detail, approvals, GitLab, WayPoint", host["via"] == "host"
      and [t for t, _ in host_calls].count("calendar.meeting_detail") == 2
      and {t for t, _ in host_calls} == {"calendar.meetings", "calendar.meeting_detail", "gitlab.list_mrs", "waypoint.requirement"})
check("1. the cancelled meeting is not opened", not any(a.get("event_id") == M3["event_id"] for t, a in host_calls))
check("1. the calendar is asked for the person's local day", any(t == "calendar.meetings" and a.get("start", "").startswith(TODAY)
                                                                 for t, a in host_calls))
check("1. exact pending-approval count (3)", host["pending_approvals"] == 3)
check("1. failing merge requests: !42 and !44 (the passing !43 is left out)", [m["number"] for m in host["failing_mrs"]] == [42, 44])
check("1. WayPoint is read only for ids named by failing merge requests", sorted(a["req_id"] for t, a in host_calls
                                                                                 if t == "waypoint.requirement") == ["REQ-101", "REQ-999"])
check("1. !42 blocks REQ-101 (REQ-999 isn't in WayPoint, so it isn't claimed)", host["blockers"] == [
    {"mr": 42, "title": "Thermal model update", "url": MRS[0]["html_url"], "ci": "failed",
     "requirements": [{"req_id": "REQ-101", "title": "Radiator sizing", "status": "In review", "project": "Rover"}]}])
codemode.available = real_available
if codemode.available():
    CALLS.clear()
    box = workflows.run("daily_ops_digest", ACTOR, PR, {"tz_offset_min": 0})
    same = {k: box[k] for k in ("pending_approvals", "failing_mrs", "blockers", "meetings")} == \
           {k: host[k] for k in ("pending_approvals", "failing_mrs", "blockers", "meetings")}
    check("1. Code Mode sandbox path gives the same brief as the host path", box["via"] == "sandbox" and same)
else:
    print("SKIP 1. sandbox path (Node isn't installed here)")

# ---------------------------------------------------------------- 2. cards
blocks = synthesizer.blocks_for([("brief.daily_ops", {}, host)], None)
kinds = [type(b).__name__ for b in blocks]
brief = next(b for b in blocks if isinstance(b, U.DailyBriefBlock))
details = [b for b in blocks if isinstance(b, U.MeetingDetailBlock)]
gl = [b for b in blocks if isinstance(b, U.GitLabMRStatusBlock)]
check("2. a brief card first, then a meeting card per meeting, a GitLab card", kinds[0] == "DailyBriefBlock" and len(details) == 2 and len(gl) == 1)
check("2. brief card: 2 live meetings, 3 approvals, 2 failing merge requests, blocking REQ-101",
      len(brief.meetings) == 2 and brief.pending_approvals == 3 and len(brief.approvals) == 3
      and brief.failing_mrs == 2 and brief.blocked_items == ["REQ-101"])
one = next(d for d in details if d.subject == "Rover Ops Catchup")
two = next(d for d in details if d.subject == "Design Review")
check("2. meeting card: every attendee's RSVP (organizer not listed as an attendee)",
      {a.name: a.rsvp for a in one.attendees} == {"Avery Example": "Accepted", "Jordan Example": "Tentative",
                                                  "Casey Example": "Declined", "Tester": "Pending"})
check("2. meeting card: Teams join link and agenda", one.join_url.startswith("https://teams.") and one.agenda == ["Thermal test results", "Next steps"])
check("2. meeting without an agenda says so explicitly", two.agenda == [] and two.agenda_note == synthesizer.NO_AGENDA)
check("2. GitLab card lists failing merge requests with what each blocks",
      [(m.mr_iid, m.pipeline_status, m.blocks) for m in gl[0].items] == [(42, "failed", ["REQ-101"]), (44, "failed", [])])
_FULL = json.loads((ROOT / "schemas" / "ui_blocks.schema.json").read_text("utf-8"))
SCHEMA = {"$defs": _FULL["$defs"], **_FULL["$defs"]["TurnResponse"]}
turn = U.TurnResponse(turn_id="t1", thread_id="s1", answer_markdown="brief", ui_blocks=blocks, sources=[]).model_dump(mode="json")
try:
    jsonschema.validate(turn, SCHEMA)
    valid = True
except jsonschema.ValidationError as e:
    print("   ", e.message[:200])
    valid = False
check("2. the whole response validates against schemas/ui_blocks.schema.json", valid)
check("2. a brief carries no document Sources", synthesizer.sources_for({"route": "agent", "citations": []}, [("brief.daily_ops", {}, host)]) == [])

# ---------------------------------------------------------------- 3. Teams cards
cards = [teams_adapter.card_for(b, OID) for b in blocks]
text = json.dumps(cards)
check("3. one Adaptive Card per block", len(cards) == len(blocks) and all(c.get("type") == "AdaptiveCard" for c in cards))
check("3. brief card shows the approval count and the blocked WayPoint item",
      "3 pending approvals" in json.dumps(cards[0]) and "REQ-101" in json.dumps(cards[0]))
check("3. the Teams meeting card has a Join button; the room meeting doesn't",
      any(a.get("title") == "Join meeting" for a in cards[kinds.index("MeetingDetailBlock")].get("actions") or [])
      and sum('"Join meeting"' in json.dumps(c) for c in cards) == 1)
check("3. no tokens or raw ids beyond the person's own oid in the cards", "Bearer" not in text and "access_token" not in text)

# ---------------------------------------------------------------- 4. chat, on demand
legacy = lambda b: {"answer": "legacy", "sources": []}  # noqa: E731
present = lambda r: r  # noqa: E731


def chat(msg, sid):
    CALLS.clear()
    return router.handle({"user": ACTOR, "message": msg, "tool_scope": "all", "session_id": sid}, present, legacy)


def steps_of(r):
    return [s.get("tool") for s in (r.get("agent_trace") or {}).get("steps") or []]


r = chat("Summarize today's brief and pending approvals", "s1-a")
ans = r.get("answer") or ""
check("4. the question runs the morning-brief workflow", steps_of(r) == ["brief.daily_ops"])
check("4. no document search, no Sources, no 'released document' refusal",
      not r.get("sources") and "released document" not in ans.lower()
      and not any(t.startswith(("sharepoint.", "index.", "documents.")) for t, _ in CALLS))
check("4. the answer: meetings, RSVPs, join link, agenda note, exact approvals, failing MRs and the blocked item",
      "2 meetings today" in ans and "accepted" in ans and "Join the Teams meeting" in ans and "No agenda" in ans
      and "3 pending approvals" in ans and "2 merge requests with a failing pipeline" in ans and "REQ-101" in ans)
check("4. no GitHub tool runs anywhere in the brief", not any("github" in t for t, _ in CALLS))
r2 = chat("pls summarise todays breif n pending approvls", "s1-b")
check("4. the typed-in-a-hurry version reaches the same workflow", steps_of(r2) == ["brief.daily_ops"])

# ---------------------------------------------------------------- 5. not connected
connect(gl=False, wp=False)
CALLS.clear()
part = workflows.run("daily_ops_digest", ACTOR, PR, {"tz_offset_min": 0})
check("5. GitLab and WayPoint not connected: skipped, named, no crash", part["merge_requests"] is None and part["failing_mrs"] == []
      and "GitLab" in part["not_connected"] and not any(t.startswith(("gitlab.", "waypoint.")) for t, _ in CALLS))
pb = synthesizer.blocks_for([("brief.daily_ops", {}, part)], None)
check("5. no GitLab card and no failing count when GitLab wasn't read",
      not any(isinstance(b, U.GitLabMRStatusBlock) for b in pb) and pb[0].failing_mrs is None)
connect(ms=False, gl=False, wp=False)
bare = workflows.run("daily_ops_digest", ACTOR, PR, {"tz_offset_min": 0})
check("5. nothing connected but approvals: still the exact approval count", bare["pending_approvals"] == 3 and bare["calendar"] is None)
connect()

# ---------------------------------------------------------------- 6. the scheduler
check("6. schedule parsing", scheduler.parse_schedule("09:00 MON-FRI") == (9, 0, {0, 1, 2, 3, 4})
      and scheduler.parse_schedule("8:30 FRI-MON") == (8, 30, {4, 5, 6, 0}) and scheduler.parse_schedule("9am") is None
      and scheduler.parse_schedule("") is None)
mon_0859 = dt.datetime(2026, 12, 14, 8, 59, tzinfo=dt.timezone.utc)
mon_0900 = mon_0859 + dt.timedelta(minutes=1)
sat_0900 = dt.datetime(2026, 12, 19, 9, 0, tzinfo=dt.timezone.utc)
sched = scheduler.parse_schedule("09:00 MON-FRI")
check("6. due at 09:00 on a weekday, not before, not at the weekend",
      not scheduler.is_due(sched, mon_0859) and scheduler.is_due(sched, mon_0900) and not scheduler.is_due(sched, sat_0900))
ist = scheduler.local_now(-330, dt.datetime(2026, 12, 14, 3, 30, tzinfo=dt.timezone.utc))
check("6. the local day follows the person's offset (03:30 UTC is 09:00 in UTC+5:30)", (ist.hour, ist.minute) == (9, 0))
SESSIONS = [{"msid": "session-a", "actor_id": ACTOR}]
ms_oauth.active_sessions = lambda: list(SESSIONS)
q = events.subscribe(ACTOR)
first = scheduler.run_due(now=mon_0900, spec="09:00 MON-FRI", tz_offset_min=0)
again = scheduler.run_due(now=mon_0900 + dt.timedelta(minutes=5), spec="09:00 MON-FRI", tz_offset_min=0)
early = scheduler.run_due(now=mon_0859 + dt.timedelta(days=1), spec="09:00 MON-FRI", tz_offset_min=0)
check("6. fires once at 09:00 for the signed-in person", [x["status"] for x in first] == ["sent"])
check("6. at most one brief per person per local day (idempotency key)", [x["status"] for x in again] == ["already_sent"]
      and again[0]["idempotency_key"] == first[0]["idempotency_key"])
check("6. nothing before the time on the next day", early == [])
got = []
while not q.empty():
    got.append(q.get_nowait()["event"])
events.unsubscribe(ACTOR, q)
check("6. a workflow_alert reaches the person's own stream, counts only",
      len(got) == 1 and got[0]["event"] == "workflow_alert" and got[0]["detail"].startswith("2 meetings · 3 pending approvals")
      and "Rover" not in got[0]["detail"] and got[0]["urgent"] is True)
check("6. the scheduled run carries cards, Teams cards and no Sources", first[0]["blocks"] and first[0]["teams_cards"]
      and first[0]["sources"] == [])
bound = []
real_build = scheduler.build
scheduler.build = lambda a, p, o=None: bound.append(ms_oauth._CURRENT.get()) or real_build(a, p, o)
scheduler.run_for("session-b", "other", 0, now=mon_0900)
scheduler.build = real_build
check("6. each run acts under that person's own session, unbound afterwards", bound == ["session-b"] and ms_oauth._CURRENT.get() == "")


def signed_out(a, **k):
    raise ms_oauth.MicrosoftNotConnected("signed out")


identity.resolve_principal = signed_out
skipped = scheduler.run_for("session-c", "gone", 0, now=mon_0900)
retry_key = scheduler.idem_key("daily_ops_digest", "gone", "2026-12-14")
identity.resolve_principal = lambda a, **k: PR
check("6. a signed-out person is skipped cleanly and can be tried again", skipped["status"] == "not_signed_in"
      and retry_key not in scheduler._RAN)
lam = scheduler.handler({"detail-type": "Scheduled Event", "detail": {"workflow": "daily_ops_digest", "tz_offset_min": "0"}}, None)
check("6. EventBridge handler: runs for the live sign-ins, never for ids in the event", lam["count"] == 1
      and lam["runs"][0]["status"] in ("sent", "already_sent"))
check("6. EventBridge handler refuses an unknown workflow", scheduler.handler({"detail": {"workflow": "rm -rf"}})["status"] == "unknown_workflow")
check("6. the local loop stays off without COSMO_DIGEST_SCHEDULE", scheduler.start() is False)

# ---------------------------------------------------------------- 7. the text cleaner
cases = {"wats on my cal tmrw": "what's on my cal tomorrow",
         "pls summarise todays breif n pending approvls": "please summarize today's brief n pending approvals",
         "show my mtgs and msgs": "show my meetings and messages", "any updates frm waypont": "any updates from waypoint",
         "open Design_doc.pdf for REQ-12 and !42": "open Design_doc.pdf for REQ-12 and !42",
         'is "mtg notes" shared?': 'is "mtg notes" shared?', "who is luis ocla?": "who is luis ocla?",
         "Summarize today's brief": "Summarize today's brief", "was the meeting cancelled": "was the meeting cancelled"}
bad = {k: normalize.clean(k) for k, v in cases.items() if normalize.clean(k) != v}
check("7. typos and shorthand resolved from the learned vocabulary; names, file names, ids, quotes and real words kept"
      + (f" {bad}" if bad else ""), not bad)
import inspect as _inspect  # noqa: E402

check("7. no hand-written word list in the cleaner", "_SHORT" not in _inspect.getsource(normalize)
      and len(normalize.vocabulary()) > 300)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
