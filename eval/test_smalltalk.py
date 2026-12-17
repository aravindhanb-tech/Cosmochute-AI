"""Questions about Cosmo itself, greetings and thanks are answered directly; work questions are not caught."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.aios import conversation, work_intents  # noqa: E402
from backend.aios.agent import Step, plan  # noqa: E402

passed = failed = 0


def check(name: str, ok: bool) -> None:
    global passed, failed
    print(("PASS " if ok else "FAIL ") + name)
    passed, failed = passed + bool(ok), failed + (not ok)


for q in ["actually what u do ?", "What can you do?", "who are you", "what is cosmo", "how can you help me", "help",
          "so what are you for?", "what should I ask?"]:
    check(f"about: {q!r}", conversation.classify(q) == "about")
check("about text names the real apps", "GitLab" in conversation._CAPABILITIES and "GitHub" not in conversation._CAPABILITIES)
check("hello", conversation.classify("Hello Cosmo!") == "greeting")
check("thanks", conversation.classify("thank you") == "thanks")
for q in ["What should I focus on today?", "what do you know about the thermal spec", "help me prepare for my next meeting",
          "Who is waiting on a reply from me?", "what did Amit say?", "what can you tell me about CR-12"]:
    check(f"work question not caught: {q!r}", conversation.classify(q) is None)

# everyday work questions get their own route, not a people or document search
route = lambda q: [s.tool for s in work_intents.steps(q, "all", Step, "2026-01-01", "2026-01-02")]  # noqa: E731
check("awaiting reply -> Teams chats", route("Who is waiting on a reply from me?") == ["teams.chats"])
check("free -> free/busy", route("Am I free tomorrow afternoon for a 30 minute call?") == ["calendar.free_busy"])
check("pending review -> approvals, MRs, CRs",
      route("What's pending for my review or approval?") == ["approvals.pending", "gitlab.list_mrs", "waypoint.change_requests"])
check("focus today -> a brief across apps", route("What should I focus on today?")[:2] == ["calendar.meetings", "teams.chats"])
check("a document review stays a document question", route("Review the thermal spec document") == [])
check("someone else's availability keeps the people route", route("Is Amit free tomorrow with Priya?") == [])
check("planner: waiting on a reply is not a people search", [s.tool for s in plan("Who is waiting on a reply from me?")[0]] == ["teams.chats"])

# a combined answer doesn't repeat "nothing found" lines or the permission list
from backend.aios.agent import Composer  # noqa: E402

miss = {"ch": {"part": "@mentions in team channels", "permission": "ChannelMessage.Read.All"}}
c = Composer(q="What should I focus on today?", tz_offset_min=0, me="me@example.test")
c.sections.append("**1 meeting** today"); c.empty += ["Nobody @mentioned you in your Teams chats.", "No open merge requests."]
c.missing = dict(miss)
out = c.render()
check("combined: found items only", "1 meeting" in out and "Nobody" not in out and "No open" not in out)
check("combined: no permission list", "ChannelMessage" not in out)
c = Composer(q="Who mentioned me?", tz_offset_min=0, me="me@example.test")
c.empty.append("Nobody @mentioned you in your Teams chats."); c.missing = dict(miss)
out = c.render()
check("single lookup: says nothing found and what it couldn't read", "Nobody" in out and "ChannelMessage.Read.All" in out)

print(f"{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
