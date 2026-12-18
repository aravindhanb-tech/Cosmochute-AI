"""Daily brief + pending approvals, then a follow-up about the meeting it returned.

  (a) Turn 1 "Summarize today's brief and pending approvals" reads today's calendar and Cosmo's own approval queue:
      no SharePoint / document lookup, no "released document" refusal, no Sources, "0 pending approvals" when empty.
  (b) Turn 2 "what about the meeting explain to me ?" resolves to Turn 1's Graph event id (GET /me/events/{id}), not a
      14-day calendarView, and shows organizer, attendees with RSVP, join link, and the agenda or the empty-agenda note.
  (c) the calendar tool asks Graph for every field it shows and turns the HTML invite body into clean plain text.

The real calendar tool code runs against a stubbed Microsoft Graph (synthetic example.test data, no network, no model calls).
Run: python eval/test_meeting_brief.py"""

import dataclasses
import datetime as dt
import os
import sys
import tempfile
import urllib.parse
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="brief-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "brief", "LOCAL_MODEL_ENDPOINT": "", "LOCAL_MODEL_ID": "",
                   "COSMO_MEMORY_MODE": "off", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "GITLAB_PROJECT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": "", "GITHUB_REPO": "",
                   "AURORA_PG_DSN": "", "COSMO_CHECKPOINT_DSN": "", "COSMO_CHECKPOINT": "", "COSMO_KERNEL": "on",
                   "BEDROCK_MODEL_ID": "", "BEDROCK_MODEL_ID_LIGHT": "", "BEDROCK_MODEL_ID_HEAVY": "", "COSMO_BEDROCK_MAX_TIER": "",
                   "COSMO_LOCAL_MODEL_HOSTS": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "brief.db"

from backend.aios import agent, capabilities, gate, identity, m365_tools, router, session_state, untrusted  # noqa: E402
from backend.aios.kernel import review, supervisor  # noqa: E402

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
capabilities._microsoft = lambda a: {"calendar.meetings", "calendar.meeting_detail", "calendar.get_meeting_details",
                                     "teams.messages", "sharepoint.ask", "sharepoint.brief"}
capabilities._github = lambda: set()
capabilities._gitlab = lambda: {"gitlab.list_mrs", "gitlab.merge_mr"}
capabilities._waypoint = lambda: set()
capabilities._CACHE.clear()

# ---------------------------------------------------------------- a stubbed Microsoft Graph (synthetic data)
TODAY = agent._today()
EVENT_ID = "AAMkADExampleEvent001="
EVENT = {
    "id": EVENT_ID, "subject": "Rover Ops Catchup", "isOrganizer": False, "isCancelled": False, "type": "singleInstance",
    "start": {"dateTime": f"{TODAY.isoformat()}T10:00:00.0000000", "timeZone": "UTC"},
    "end": {"dateTime": f"{TODAY.isoformat()}T10:30:00.0000000", "timeZone": "UTC"},
    "organizer": {"emailAddress": {"name": "Riley Example", "address": "riley@example.test"}},
    "attendees": [
        {"type": "required", "status": {"response": "accepted"}, "emailAddress": {"name": "Avery Example", "address": "avery@example.test"}},
        {"type": "required", "status": {"response": "tentativelyAccepted"}, "emailAddress": {"name": "Jordan Example", "address": "jordan@example.test"}},
        {"type": "optional", "status": {"response": "declined"}, "emailAddress": {"name": "Casey Example", "address": "casey@example.test"}},
        {"type": "required", "status": {"response": "none"}, "emailAddress": {"name": "Tester", "address": "tester@example.test"}},
    ],
    "isOnlineMeeting": True, "onlineMeetingProvider": "teamsForBusiness",
    "onlineMeeting": {"joinUrl": "https://teams.example.test/l/meetup-join/example"},
    "webLink": "https://outlook.example.test/calendar/item/example", "responseStatus": {"response": "notResponded"},
    "location": {"displayName": "Microsoft Teams Meeting"}, "bodyPreview": "",
    "body": {"contentType": "html", "content": "<html><head><style>p{color:red}</style></head><body>"
                                               "<div>________________________________________________</div>"
                                               "<div>Microsoft Teams meeting</div><div>Join on your computer</div></body></html>"},
    "recurrence": {"pattern": {"type": "weekly", "interval": 1, "daysOfWeek": ["monday", "thursday"]},
                   "range": {"type": "noEnd", "startDate": TODAY.isoformat()}},
    "showAs": "busy", "importance": "normal", "hasAttachments": False, "createdDateTime": "2026-01-01T00:00:00Z",
}
PATHS: list[str] = []


class FakePerms(m365_tools.Perms):
    def graph(self, path, part):
        PATHS.append(path)
        if path.startswith(f"/me/events/{EVENT_ID}"):
            return dict(EVENT)
        return None

    def pages(self, path, part, max_pages=5):
        PATHS.append(path)
        return [dict(EVENT)] if path.startswith("/me/calendarView") else []


m365_tools.Perms.load = classmethod(lambda cls, actor_id: FakePerms(actor_id, ["Calendars.Read", "User.Read"], "test"))

# ---------------------------------------------------------------- a GitLab change to stage (no network)
COMMITS = []
gate.REGISTRY["gitlab.merge_mr"] = dataclasses.replace(
    gate.REGISTRY["gitlab.merge_mr"],
    preview=lambda ctx, p: {"title": f"Merge MR !{p.get('number')}", "target": "example-group/rover",
                            "summary": [["Merge request", f"!{p.get('number')}"]], "diff": f"merge !{p.get('number')} into main"},
    commit=lambda ctx, p: COMMITS.append(p) or {"merged": True})

DOCS = ("sharepoint.ask", "sharepoint.brief", "index.answer", "documents.open_file")
CALLS: list[str] = []
_orig_invoke = gate.invoke


def _spy(actor_id, name, args=None, *a, **k):
    CALLS.append(name)
    return _orig_invoke(actor_id, name, args, *a, **k)


gate.invoke = _spy
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(msg, sid):
    n, p = len(CALLS), len(PATHS)
    r = router.handle({"user": ACTOR, "message": msg, "tool_scope": "all", "session_id": sid}, present, legacy)
    return r, CALLS[n:], PATHS[p:]


def kern(r):
    return (r.get("agent_trace") or {}).get("kernel") or {}


def tools_run(r):
    return [s.get("tool") for s in (r.get("agent_trace") or {}).get("steps") or []]


def snap(sid):
    return supervisor.snapshot(session_state.key_for(PR, {"session_id": sid}))


# ---------------------------------------------------------------- (c) the calendar tool itself
res = m365_tools.calendar_meetings(gate.Ctx(ACTOR, PR, untrusted.USER_INTENT), {"start": TODAY.isoformat(),
                                                                                 "end": (TODAY + dt.timedelta(days=1)).isoformat()})
sel = urllib.parse.parse_qs(urllib.parse.urlparse(PATHS[-1]).query).get("$select", [""])[0].split(",")
need = ["id", "subject", "start", "end", "organizer", "attendees", "location", "isOnlineMeeting", "onlineMeeting", "bodyPreview",
        "body", "recurrence", "showAs", "importance", "webLink"]
check("(c) calendarView selects every field Cosmo shows", all(f in sel for f in need))
m = (res.get("meetings") or [{}])[0]
check("(c) the meeting keeps its Graph event id, organizer email, RSVPs, join link, recurrence and status",
      m.get("event_id") == EVENT_ID and m["organizer"]["email"] == "riley@example.test"
      and {a["response"] for a in m["attendees"]} == {"accepted", "tentative", "declined", "no response"}
      and m["join_url"].startswith("https://teams.example.test") and m["recurrence"] == "Weekly on Mon, Thu" and m["show_as"] == "Busy")
check("(c) an invite holding only Teams join boiler-plate and styles has no agenda", m.get("agenda") == "")
clean = m365_tools.clean_body("<html><head><style>.x{}</style><script>bad()</script></head><body><p>Agenda</p><ul><li>Wheel test"
                              "</li><li>Thermal&nbsp;vac</li></ul><!-- c --><div>______________________</div><div>Meeting ID: 1</div></body></html>")
check("(c) HTML invite bodies become clean plain text", clean == "Agenda\n\n- Wheel test\n- Thermal vac" or
      clean.replace("\n\n", "\n") == "Agenda\n- Wheel test\n- Thermal vac")
detail = m365_tools.calendar_get_meeting_details(gate.Ctx(ACTOR, PR, untrusted.USER_INTENT), {"event_id": EVENT_ID})
check("(c) get_meeting_details reads GET /me/events/{event_id} with the full $select",
      PATHS[-1].startswith(f"/me/events/{EVENT_ID}?") and "recurrence" in PATHS[-1] and (detail.get("meeting") or {}).get("event_id") == EVENT_ID)
check("(c) get_meeting_details is served by mcp_calendar_mail", "calendar.get_meeting_details" in __import__(
    "backend.aios.mcp", fromlist=["tools_for"]).tools_for("mcp_calendar_mail"))

# ---------------------------------------------------------------- (a) Turn 1: brief + approvals (empty queue)
SID = "brief-conv"
r1, c1, p1 = chat("Summarize today's brief and pending approvals", SID)
a1 = r1.get("answer") or ""
inner1 = [x.get("tool") for s in (r1.get("agent_trace") or {}).get("steps") or [] for x in (s.get("result") or {}).get("steps") or []]
check("(a) turn 1 runs the morning-brief workflow (calendar, approvals; no documents)", tools_run(r1) == ["brief.daily_ops"]
      and kern(r1).get("domain") == "m365_teams" and any("calendarView" in x for x in p1)
      and not any(t.startswith(("sharepoint.", "index.", "documents.")) for t in inner1))
check("(a) turn 1: zero SharePoint / document lookups and no 'released document' refusal",
      not any(t in DOCS for t in c1) and "released document" not in a1.lower() and "couldn't find a released" not in a1.lower())
check("(a) turn 1: today's meeting and a live '0 pending approvals'", "Rover Ops Catchup" in a1 and "0 pending approvals" in a1)
check("(a) turn 1: calendarView covers today only", any(p.startswith("/me/calendarView") and f"startDateTime={TODAY.isoformat()}" in p
                                                       for p in p1))
check("(a) turn 1: no Sources for calendar and approvals", not r1.get("sources") and not r1.get("source_cards"))
s1 = snap(SID)
check("(a) SharedGraphState holds the meeting's event id, subject and organizer email",
      f"meeting:{EVENT_ID}" in (s1.get("active_entity_ids") or [])
      and any(e.get("event_id") == EVENT_ID and e.get("title") == "Rover Ops Catchup" and e.get("organizer_email") == "riley@example.test"
              for e in s1.get("active_entities") or []))

# ---------------------------------------------------------------- (b) Turn 2: "what about the meeting explain to me ?"
r2, c2, p2 = chat("what about the meeting explain to me ?", SID)
a2 = r2.get("answer") or ""
check("(b) turn 2 resolves to turn 1's event id", tools_run(r2) == ["calendar.get_meeting_details"]
      and any(p.startswith(f"/me/events/{EVENT_ID}") for p in p2) and kern(r2).get("turn") == "continue")
check("(b) turn 2 does not re-query a calendar window", not any(p.startswith("/me/calendarView") for p in p2)
      and "meetings** ·" not in a2)
check("(b) turn 2 shows the Meeting Details view", "**Meeting Details**" in a2 and "Rover Ops Catchup" in a2
      and "Recurrence:** Weekly on Mon, Thu" in a2 and "Status:** Busy" in a2)
check("(b) turn 2 shows the organizer and every attendee with RSVP", "Riley Example (riley@example.test)" in a2
      and "Avery Example — Accepted" in a2 and "Jordan Example — Tentative" in a2 and "Casey Example — Declined · optional" in a2
      and "Tester — Pending" in a2)
check("(b) turn 2 shows the Teams join link", "](https://teams.example.test/l/meetup-join/example)" in a2)
check("(b) turn 2 states the invite has no agenda", "No agenda or description was included in this calendar invite." in a2)
check("(b) turn 2: no document lookups, no Sources, no internal jargon", not any(t in DOCS for t in c2)
      and not r2.get("source_cards") and "gate" not in a2.lower())

# ---------------------------------------------------------------- a staged change appears in the next brief
staged = gate.invoke(ACTOR, "gitlab.merge_mr", {"number": 12}, provenance=untrusted.USER_INTENT)
aid = (staged.get("approval") or {}).get("approval_id", "")
review.open_review(ACTOR, {"approval": staged.get("approval"), "status": staged.get("status"), "tool": "gitlab.merge_mr"})
r3, c3, _ = chat("pending approvals?", "brief-conv-2")
a3 = r3.get("answer") or ""
check("approvals: the live queue shows the staged GitLab merge", bool(aid) and "1 pending approval" in a3 and "Merge MR !12" in a3
      and not COMMITS and not any(t in DOCS for t in c3))
check("approvals: asking never commits anything", not COMMITS and gate.pending(ACTOR) and gate.pending(ACTOR)[0]["status"] == "staged")
r4, c4, _ = chat("what does the EX-COS pdf in SharePoint say about the approvals process?", "brief-conv-3")
check("a document question about approvals is not answered from the approval queue", "approvals.pending" not in tools_run(r4)
      and "pending approval" not in (r4.get("answer") or "").lower())

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
