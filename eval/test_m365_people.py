"""Teams groups/members/posts, people lookup, free/busy and approval-gated meeting booking against a fake Microsoft
Graph (synthetic example.test identities, no network). Missing permissions are named, never faked as empty.
Run: python eval/test_m365_people.py"""

import datetime as dt
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="m365-people-"))
ACCOUNT = "tester@example.test"
OID, TID = str(uuid.uuid4()), str(uuid.uuid4())
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "m365-people", "MICROSOFT_ALLOWED_ACCOUNTS": ACCOUNT,
                   "LOCAL_MODEL_ENDPOINT": "", "COSMO_MODEL_ENDPOINT": "", "CLOUD_BEDROCK_ENABLED": "false"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "people_test.db"

from backend.aios import agent, gate, identity, m365_people as MP, session_state, untrusted  # noqa: E402
from backend.aios.gate import GateDenied  # noqa: E402
from backend.connectors import ms_oauth  # noqa: E402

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
Z = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.000Z")  # noqa: E731
MEMBERS = [{"userId": OID, "displayName": "Me Tester", "email": ACCOUNT},
           {"userId": "u2", "displayName": "Avery Example", "email": "avery@example.test"},
           {"userId": "u3", "displayName": "Riley Example", "email": "riley@example.test"},
           {"userId": "u4", "displayName": "Sam Sample", "email": "sam@example.test"}]
CHATS = [{"id": "g1", "chatType": "group", "topic": "Rover Ops", "webUrl": "https://teams.example.test/g1", "members": MEMBERS,
          "lastMessagePreview": {"createdDateTime": Z(NOW - dt.timedelta(hours=1)), "from": {"user": {"displayName": "Riley Example"}},
                                 "body": {"content": "<p>Wheel test moved to Friday</p>"}}},
         {"id": "o1", "chatType": "oneOnOne", "topic": "", "webUrl": "https://teams.example.test/o1", "members": MEMBERS[:2]},
         {"id": "g2", "chatType": "group", "topic": "Thermal Huddle", "webUrl": "https://teams.example.test/g2",
          "members": [MEMBERS[0], MEMBERS[3]]}]
MSGS = [{"id": "m1", "messageType": "message", "createdDateTime": Z(NOW - dt.timedelta(hours=1)),
         "from": {"user": {"id": "u3", "displayName": "Riley Example"}}, "body": {"content": "Wheel test moved to Friday"}},
        {"id": "m2", "messageType": "message", "createdDateTime": Z(NOW - dt.timedelta(hours=2)),
         "from": {"user": {"id": OID, "displayName": "Me Tester"}}, "body": {"content": "my own status update"}}]
SCOPES = ["Calendars.Read", "Calendars.ReadWrite", "Chat.Read", "Chat.ReadBasic", "Team.ReadBasic.All",
          "Channel.ReadBasic.All", "User.Read"]
ST = {"scopes": list(SCOPES), "calls": [], "events": [], "busy": {}}


def _day(h, m=0, days=1):
    d = (NOW + dt.timedelta(days=days)).replace(hour=h, minute=m)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


TOMORROW_10 = _day(10)
ST["busy"] = {"avery@example.test": [(TOMORROW_10, TOMORROW_10 + dt.timedelta(hours=1))]}


def fake_graph(actor, method, path, body=None, write=False, **kw):
    ms_oauth._check_path(method, path, write=write)  # the real transport allow-list still applies
    ST["calls"].append((method, path.split("?")[0]))
    bare = path.split("?")[0]
    if bare == "/me/chats":
        return {"value": CHATS}
    if bare.startswith("/chats/") and bare.endswith("/messages"):
        return {"value": MSGS if "/g1/" in bare else []}
    if bare.startswith("/chats/") and bare.endswith("/members"):
        cid = bare.split("/")[2]
        return {"value": next(c["members"] for c in CHATS if c["id"] == cid)}
    if bare == "/me/joinedTeams":
        return {"value": [{"id": "t1", "displayName": "Avionics"}]}
    if bare == "/teams/t1/channels":
        return {"value": [{"id": "ch1", "displayName": "General"}]}
    if bare == "/me/calendarView":
        return {"value": [{"organizer": {"emailAddress": {"name": "Jordan Lee", "address": "jordan@example.test"}}, "attendees": []}]}
    if bare == "/users":
        return {"value": [{"id": "u9", "displayName": "Priya Directory", "mail": "priya@example.test", "jobTitle": "Engineer"}]}
    if method == "POST" and bare == "/me/calendar/getSchedule":
        out = []
        for e in body["schedules"]:
            items = [{"status": "busy", "start": {"dateTime": s.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"},
                      "end": {"dateTime": t.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"}} for s, t in ST["busy"].get(e, [])]
            out.append({"scheduleId": e, "scheduleItems": items,
                        "workingHours": {"daysOfWeek": ["monday", "tuesday", "wednesday", "thursday", "friday"],
                                         "startTime": "09:00:00.0000000", "endTime": "17:00:00.0000000", "timeZone": {"name": "UTC"}}})
        return {"value": out}
    if method == "POST" and bare == "/me/events":
        ST["events"].append(body)
        return {"id": "ev-new", "subject": body["subject"], "webLink": "https://outlook.example.test/ev-new",
                "onlineMeeting": {"joinUrl": "https://teams.example.test/join/new"} if body.get("isOnlineMeeting") else None}
    raise ms_oauth.GraphError(404, "NotFound", path)


ms_oauth.graph = fake_graph
ms_oauth.is_connected = lambda actor: True
ms_oauth.token_scopes = lambda actor: {"scopes": list(ST["scopes"]), "source": "access token scp claim"}
ctx = gate.Ctx(ACTOR, pr, untrusted.USER_INTENT)

# ---------------------------------------------------------------- transport allow-list
ok = lambda m, p, **k: (ms_oauth._check_path(m, p, **k), True)[1]  # noqa: E731


def blocked(m, p, **k):
    try:
        ms_oauth._check_path(m, p, **k)
    except Exception:
        return True
    return False


check("transport: directory search GET /users allowed", ok("GET", "/users?$filter=startswith(displayName,'a')"))
check("transport: another user's mailbox/calendar still blocked", blocked("GET", "/users/u2/calendar") and blocked("GET", "/users/u2/messages"))
check("transport: chat members readable", ok("GET", "/chats/abc/members"))
check("transport: free/busy POST allowed", ok("POST", "/me/calendar/getSchedule"))
check("transport: event create only as an approved write", blocked("POST", "/me/events") and ok("POST", "/me/events", write=True))
check("transport: other writes still blocked", blocked("PATCH", "/me/events/1", write=True) and blocked("POST", "/me/sendMail", write=True))

# ---------------------------------------------------------------- chats, groups, members, posts
r = MP.teams_chats(ctx, {"kind": "group"})
check("chats: only group chats when asked", [c["name"] for c in r["chats"]] and all(c["kind"] == "group" for c in r["chats"]) and r["total"] == 2)
g = next(c for c in r["chats"] if c["topic"] == "Rover Ops")
check("chats: members and exact count", g["member_count"] == 4 and {m["name"] for m in g["members"]} >= {"Avery Example", "Riley Example"})
check("chats: latest post with sender", g["last"]["from"] == "Riley Example" and "Wheel test" in g["last"]["snippet"])
r = MP.teams_chats(ctx, {"name": "rover ops", "posts": True})
check("chats: name filter + recent posts include my own", r["total"] == 1 and {p["snippet"][:12] for p in r["posts"]} >= {"my own statu"}
      and any(p.get("you") for p in r["posts"]))
r = MP.teams_members(ctx, {"name": "Rover Ops"})
check("members: chat member count", r["groups"] and r["groups"][0]["count"] == 4 and not r["missing"])
r = MP.teams_members(ctx, {"name": "Avionics", "team": "Avionics"})
check("members: team members need TeamMember.Read.All -> named, not empty",
      not r["groups"] and any(m["permission"] == "TeamMember.Read.All" for m in r["missing"])
      and ("GET", "/teams/t1/members") not in ST["calls"])
r = MP.teams_members(ctx, {"name": "General", "channel": "General"})
check("members: channel members need ChannelMember.Read.All -> named",
      any(m["permission"] == "ChannelMember.Read.All" for m in r["missing"]))

# ---------------------------------------------------------------- people
r = MP.people_find(ctx, {"name": "Avery"})
check("people: without directory permission, found from chats and User.ReadBasic.All named",
      [p["email"] for p in r["people"]] == ["avery@example.test"] and not r["directory_searched"]
      and any(m["permission"] == "User.ReadBasic.All" for m in r["missing"]) and ("GET", "/users") not in ST["calls"])
r = MP.people_find(ctx, {"name": "Jordan"})
check("people: meeting organisers count as known people", r["people"] and r["people"][0]["source"] == "your meetings")
ST["scopes"].append("User.ReadBasic.All")
r = MP.people_find(ctx, {"name": "Priya"})
check("people: directory search when User.ReadBasic.All is granted", r["directory_searched"] and r["people"][0]["job_title"] == "Engineer"
      and not r["missing"])
ST["scopes"].remove("User.ReadBasic.All")
r = MP.people_find(ctx, {"name": "Example"})
check("people: ambiguous name returns every candidate", len(r["people"]) == 2)

# ---------------------------------------------------------------- free/busy
r = MP.calendar_free_busy(ctx, {"people": ["Avery"], "day": TOMORROW_10.strftime("%Y-%m-%d"), "duration": 60})
av = r["people"][0] if r["people"] else {}
check("free/busy: getSchedule for me + the person", any(c == ("POST", "/me/calendar/getSchedule") for c in ST["calls"]))
check("free/busy: busy block reported", av.get("busy") and av["busy"][0]["start"].startswith(TOMORROW_10.strftime("%Y-%m-%dT10:00")))
check("free/busy: shared free slots skip the busy hour and stay in working hours",
      r["slots"] and all(not s["start"].endswith("T10:00:00Z") for s in r["slots"])
      and all("09:00" <= s["start"][11:16] < "17:00" for s in r["slots"]))
r = MP.calendar_free_busy(ctx, {"people": ["Example"], "day": "tomorrow"})
check("free/busy: ambiguous name asks which one", r["unresolved"] and len(r["unresolved"][0]["candidates"]) == 2)
check("parse: day/time/duration", MP.parse_time("3:30 pm") == dt.time(15, 30) and MP.parse_duration("45 min") == 45
      and MP.parse_duration("an hour") == 60 and MP.parse_day("tomorrow", dt.timezone.utc) == (NOW + dt.timedelta(days=1)).date())

# ---------------------------------------------------------------- booking: staged -> inspect -> approve, once
args = {"subject": "Wheel test plan", "attendees": ["Avery"], "start": MP._utc(TOMORROW_10), "duration": 30, "online": True}
def _try(f):
    try:
        f()
    except GateDenied:
        return True
    return False


check("book: model-proposed booking is refused without the user's own words",
      _try(lambda: gate.invoke(ACTOR, "calendar.book_meeting", dict(args), provenance=untrusted.MODEL, principal=pr)))
st = gate.invoke(ACTOR, "calendar.book_meeting", dict(args), provenance=untrusted.USER_INTENT, principal=pr)
a = st.get("approval") or {}
check("book: staged for approval, nothing sent yet", st["status"] == "approval_required" and not ST["events"])
check("book: preview shows attendee, Teams yes, and the clash warning",
      "avery@example.test" in str(a.get("summary")) and ["Teams meeting", "yes"] in [list(x) for x in a.get("summary") or []]
      and any("busy" in w for w in a.get("warnings") or []))
check("book: approving without review is refused", _try(lambda: gate.approve_and_commit(ACTOR, a["approval_id"], "k", "h")))
ins = gate.inspect(ACTOR, a["approval_id"])
idem = ins.get("idem_key") or a.get("idem_key")
done = gate.approve_and_commit(ACTOR, a["approval_id"], idem, ins["diff_hash"])
again = gate.approve_and_commit(ACTOR, a["approval_id"], idem, ins["diff_hash"])
ev = ST["events"][0] if ST["events"] else {}
check("book: one POST /me/events after approval; repeat is deduplicated", len(ST["events"]) == 1 and again.get("deduplicated"))
check("book: Teams meeting + attendee + transactionId",
      ev.get("isOnlineMeeting") and ev.get("onlineMeetingProvider") == "teamsForBusiness"
      and ev["attendees"][0]["emailAddress"]["address"] == "avery@example.test" and len(ev.get("transactionId", "")) >= 16)
st = gate.invoke(ACTOR, "calendar.book_meeting", {"subject": "x", "attendees": ["Example"], "start": MP._utc(TOMORROW_10)},
                 provenance=untrusted.USER_INTENT, principal=pr)
check("book: ambiguous attendee is blocked with candidates", st["status"] == "blocked"
      and "riley@example.test" in (st["approval"].get("blocked") or ""))
ST["scopes"].remove("Calendars.ReadWrite")
st = gate.invoke(ACTOR, "calendar.book_meeting", {"subject": "y", "attendees": ["Avery"], "start": MP._utc(TOMORROW_10)},
                 provenance=untrusted.USER_INTENT, principal=pr)
check("book: without Calendars.ReadWrite it is blocked and names the permission",
      st["status"] in ("blocked", "denied") or "Calendars.ReadWrite" in str(st))
ST["scopes"].append("Calendars.ReadWrite")

# ---------------------------------------------------------------- routing (planner) + answers
P = lambda q: [(s.tool, s.args) for s in agent.plan(q)[0]]  # noqa: E731
check("route: 'any group chats?' -> teams.chats kind=group", P("are there any group chats?")[0][0] == "teams.chats"
      and P("are there any group chats?")[0][1].get("kind") == "group")
check("route: 'how many members in the Rover Ops group' -> teams.members",
      P("how many members are in the Rover Ops group?") == [("teams.members", {"name": "Rover Ops", "kind": "group"})])
check("route: 'members in each group chat' -> group chats only, no bogus name",
      P("how many members are in each group chat?") == [("teams.members", {"kind": "group"})])
check("route: 'members in my teams' -> Teams teams", P("how many members are in my teams?") == [("teams.members", {"kind": "team"})])
r = MP.teams_members(ctx, {"kind": "group"})
check("members: kind=group leaves out 1:1 chats", r["groups"] and all(g["kind"] == "group chat" for g in r["groups"]))
r = MP.teams_members(ctx, {"name": "Avery"})
check("members: 1:1 chat is named after the other person", any(g["where"] == "1:1 chat with Avery Example" for g in r["groups"]))
r = MP.teams_members(ctx, {"kind": "team"})
check("members: my teams listed by name, member list's permission named",
      r["teams_without_members"] == ["Avionics"] and any(m["permission"] == "TeamMember.Read.All" for m in r["missing"]))
check("route: 'did anyone post in Rover Ops chat' -> teams.chats with posts",
      P("did anyone post in the Rover Ops chat?")[0][0] == "teams.chats" and P("did anyone post in the Rover Ops chat?")[0][1]["posts"])
fb = P("is Avery free tomorrow?")
check("route: 'is Avery free tomorrow' -> free_busy", fb and fb[0][0] == "calendar.free_busy" and fb[0][1]["people"] == ["Avery"]
      and fb[0][1]["day"] == "tomorrow")
bk = P("book a 45 min Teams meeting with Avery and Riley tomorrow at 3pm about wheel tests")
check("route: booking parsed (attendees, day, time, duration, online, subject)",
      bk and bk[0][0] == "calendar.book_meeting" and bk[0][1]["attendees"] == ["Avery", "Riley"] and bk[0][1]["day"] == "tomorrow"
      and bk[0][1]["time"] == "3pm" and bk[0][1]["duration"] == 45 and bk[0][1]["online"] and bk[0][1]["subject"] == "wheel tests")
check("route: 'who is Avery Example' -> people.find first (documents only when the directory has nobody)",
      P("who is Avery Example?")[0] == ("people.find", {"name": "Avery Example"}))
check("route: plain 'my meetings tomorrow' still goes to calendar.meetings",
      P("what meetings do I have tomorrow?")[0][0] == "calendar.meetings")

res = agent.run(ACTOR, "how many members are in the Rover Ops group?")
check("answer: member count in plain words, no Sources", "4 members" in res["answer"] and not res.get("sources"))
res = agent.run(ACTOR, "how many members are in the Avionics team?")
check("answer: missing permission named plainly (not empty, no admin/gate jargon)",
      "TeamMember.Read.All" in res["answer"] and "gate" not in res["answer"].lower() and "admin" not in res["answer"].lower())
state = session_state.absorb(session_state.empty(),
                             [("people.find", {"name": "Avery"}, {"people": [{"name": "Avery Example", "email": "avery@example.test"}]})],
                             "who is avery", "live")
fu = agent.with_focus_people(agent._people_steps("is she free tomorrow?"), state)
check("follow-up: 'is she free tomorrow' uses the person in focus", fu and fu[0].args["people"] == ["avery@example.test"])

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
