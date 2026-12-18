"""'Did I attend that meeting?': answered from what the person's own sign-in can read, never guessed.

  joined / not joined   the meeting chat's "call ended" event (callEndedEventMessageDetail.callParticipants)
  otherwise             ended status + invite reply + whether they posted in the meeting chat, with a plain note that
                        the full join list is only given to the organizer
  recurring meetings    share one chat: only events around this occurrence count
Synthetic example.test data, stubbed Graph. Run: python eval/test_attendance.py"""

import datetime as dt
import os
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("COSMO_LLM_MODE", "deterministic")

from backend.aios import agent, m365_tools as mt  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ME, OTHER = "oid-me", "oid-riley"
NOW = dt.datetime.now(dt.timezone.utc)
CHAT = "19:meeting_EXAMPLE123@thread.v2"
JOIN = "https://teams.example.test/l/meetup-join/" + urllib.parse.quote(CHAT) + "/0?context=x"


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.0000000")


def rec(start, end, response="accepted", teams=True):
    return {"start": iso(start), "end": iso(end), "teams_meeting": teams, "join_url": JOIN if teams else "",
            "your_response": response, "subject": "Example sync", "organizer": {"name": "Riley Example", "email": ""},
            "you_organized": False}


def call_ended(at, ids):
    return {"createdDateTime": at.isoformat(), "messageType": "systemEventMessage", "from": None,
            "eventDetail": {"@odata.type": "#microsoft.graph.callEndedEventMessageDetail",
                            "callParticipants": [{"participant": {"user": {"id": i}}} for i in ids]}}


def said(at, who):
    return {"createdDateTime": at.isoformat(), "messageType": "message", "from": {"user": {"id": who}}, "body": {"content": "hi"}}


class P:  # the parts of Perms the signal uses
    actor_id = "me"

    def __init__(self, chats=True):
        self.chats = chats

    def has(self, cap):
        return self.chats


CHAT_MESSAGES = []


class FakeMs:
    @staticmethod
    def graph(actor, method, path):
        if "/chats/" not in path:
            raise AssertionError(path)
        if CHAT_MESSAGES is None:
            raise PermissionError("not a member")
        return {"value": CHAT_MESSAGES}

    @staticmethod
    def graph_id(v, what):
        return urllib.parse.quote(v, safe=":@._-")


mt._ms = lambda: FakeMs

start, end = NOW - dt.timedelta(hours=2), NOW - dt.timedelta(hours=1)
CHAT_MESSAGES[:] = [call_ended(end, [OTHER, ME])]
a = mt.attendance_signal(P(), rec(start, end), ME)
check("call record lists you -> joined", a["status"] == "ended" and a["joined"] is True)

CHAT_MESSAGES[:] = [call_ended(end, [OTHER])]
a = mt.attendance_signal(P(), rec(start, end), ME)
check("call record without you -> not in the call", a["joined"] is False)

CHAT_MESSAGES[:] = [call_ended(end - dt.timedelta(days=7), [ME]), said(start - dt.timedelta(days=7), ME)]
a = mt.attendance_signal(P(), rec(start, end, response="no response"), ME)
check("recurring meeting: last week's call and message don't count for today", a["joined"] is None and not a["posted"])
line = agent._attendance_line({"attendance": a})
check("no record + no reply + no chat message -> says so, 'likely not attended', no claim of proof",
      "no call record" in line and "likely not attended" in line and "joined the call" not in line)

CHAT_MESSAGES[:] = [said(start + dt.timedelta(minutes=5), ME)]
a = mt.attendance_signal(P(), rec(start, end), ME)
check("you posted in the meeting chat during it -> shown", a["posted"] is True and "you posted" in agent._attendance_line({"attendance": a}))

a = mt.attendance_signal(P(), rec(NOW + dt.timedelta(hours=1), NOW + dt.timedelta(hours=2)), ME)
check("a meeting later today -> not started, nothing read", a["status"] == "upcoming" and not a["chat_read"])

a = mt.attendance_signal(P(chats=False), rec(start, end), ME)
check("no chat permission -> skipped cleanly, invite reply still shown", a["joined"] is None and not a["chat_read"]
      and "accepted" in agent._attendance_line({"attendance": a}))

CHAT_MESSAGES = None
a = mt.attendance_signal(P(), rec(start, end), ME)
check("a meeting chat you aren't in -> skipped quietly, no crash", a["joined"] is None and not a["chat_read"])

for q, want in [("what about today meeting if i attended or not ?", True), ("did I miss the standup", True),
                ("did we join the design review?", True), ("what meetings do I have tomorrow", None), ("who attended the review", None)]:
    st = agent.plan(q)[0]
    check(f"plan: '{q}' -> attendance {want}", st and st[0].tool == "calendar.meetings" and st[0].args.get("attendance") == want)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
