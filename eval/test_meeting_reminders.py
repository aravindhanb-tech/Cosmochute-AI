"""Meeting reminders: a meeting someone booked with you, the once-a-day "your meetings today" card, the "starts in N min"
reminder (30 minutes before), and a clash warning whenever two meetings you haven't declined overlap.
Synthetic example.test calendar, stubbed tool calls, no network. Run: python eval/test_meeting_reminders.py"""

import datetime as dt
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("COSMO_LLM_MODE", "deterministic")

from backend.aios import notifications as N  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


NOW = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
N._now = lambda: NOW


def ev(eid, subject, start_min, dur_min, org="Riley Example", mine=False, resp="accepted", booked_min_ago=600, cancelled=False):
    s, e = NOW + dt.timedelta(minutes=start_min), NOW + dt.timedelta(minutes=start_min + dur_min)
    return {"event_id": eid, "ref": eid, "subject": subject, "start": s.isoformat(), "end": e.isoformat(),
            "organizer": {"name": org, "email": f"{org.split()[0].lower()}@example.test"}, "you_organized": mine,
            "your_response": resp, "attendees": [], "teams_meeting": True, "online": True, "join_url": "https://teams.example.test/j/" + eid,
            "web_link": "", "booked_at": (NOW - dt.timedelta(minutes=booked_min_ago)).isoformat(), "cancelled": cancelled,
            "location": "", "agenda": "", "recurrence": ""}


CAL = [
    ev("a", "Design review", 25, 60),                                     # starts in 25 min
    ev("b", "Supplier call", 45, 30, org="Sam Example", booked_min_ago=20),  # booked 20 min ago, overlaps Design review
    ev("c", "1:1 with Alex", 180, 30, mine=True),                         # later today, no clash
    ev("d", "Old sync", 30, 30, resp="declined"),                          # declined: never a clash, never reminded
    ev("e", "Cancelled thing", 50, 30, cancelled=True),
]
N._call = lambda actor, principal, tool, args: {"meetings": [dict(x) for x in CAL]}

soon = N.meetings("me", None)
m = next((x for x in soon if x["kind"] == "meeting" and x["title"] == "Design review"), None)
check("30-minute reminder: 'Starts in 25 min' for the meeting about to start", m is not None and m["detail"].startswith("Starts in 25 min"))
check("the reminder warns that it overlaps the supplier call", m is not None and "Supplier call" in m["detail"]
      and [c["subject"] for c in m["meeting"]["clashes"]] == ["Supplier call"])
check("declined and cancelled meetings are never reminded or counted as clashes",
      not any(x["title"] in ("Old sync", "Cancelled thing") for x in soon)
      and all(c["subject"] not in ("Old sync", "Cancelled thing") for c in m["meeting"]["clashes"]))

td = next((x for x in soon if x["kind"] == "today"), None)
check("today card: every meeting still ahead today, in order", td is not None
      and [i["subject"] for i in td["today"]] == ["Design review", "Supplier call", "1:1 with Alex"])
check("today card flags the overlap and is marked urgent", td is not None and "overlap" in td["detail"] and td["urgent"]
      and any(i["clashes"] for i in td["today"]) and not next(i for i in td["today"] if i["subject"] == "1:1 with Alex")["clashes"])
check("today card has one id per day (shown once a day)", td is not None and td["id"] == N.today("me", None)[0]["id"])

inv = N.invites("me", None)
b = next((x for x in inv if x["title"] == "Supplier call"), None)
check("someone booked a meeting with you -> invite with who, and the clash", b is not None and "Sam Example invited you" in b["detail"]
      and "clashes with “Design review”" in b["detail"])
check("meetings you organised yourself are not 'invites'", not any(x["title"] == "1:1 with Alex" for x in inv))

N._TZ.set(0)
late = NOW.replace(hour=23, minute=0)
N._now = lambda: late
CAL[:] = [ev("t", "Tomorrow standup", 120, 15)]          # 01:00 tomorrow in UTC
N._now = lambda: late
CAL[:] = [{**CAL[0], "start": (late + dt.timedelta(hours=2)).isoformat(), "end": (late + dt.timedelta(hours=2, minutes=15)).isoformat()}]
check("a meeting after midnight (UTC viewer) is not 'today'", N.today("me", None) == [])
N._TZ.set(-300)                                          # a viewer 5 h behind UTC: still the same evening for them
check("...but for a viewer whose day hasn't ended, it is", len(N.today("me", None)) == 1)
N._TZ.set(0)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
