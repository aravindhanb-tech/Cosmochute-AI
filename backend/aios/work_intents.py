"""Everyday work questions an assistant must answer directly, routed before the generic rules.

    "What should I focus on today?"          today's meetings, who is waiting on you, @mentions, reviews and approvals
    "Who is waiting on a reply from me?"     chats where someone else posted last (last 7 days)
    "What's pending for my review/approval?" Cosmo's approval queue, open merge requests, WayPoint change requests
    "Am I free tomorrow afternoon?"          your free/busy for that day and part of the day, with open slots
    "Who is <name>?"                         your organisation's directory first, then where your documents mention them
    "Why is the pipeline failing?"           GitLab CI triage: failed jobs, the merge request, blocked WayPoint items, owner

These are specialists in the arbiter's sense: the question names the job, so it is not handed to a people search
("waiting on" is not a name) or a document search ("review" is not a document). Wording only; no names, no data.
"""
from __future__ import annotations

import re
from typing import Any

_NAMES_A_DOC = re.compile(r"\b(?:document|doc|pdf|file|spec|report|sheet|deck|share\s*point|one\s*drive)s?\b|\.(?:pdf|docx?|xlsx?|md)\b", re.I)

FOCUS = re.compile(r"\b(?:what\s+should\s+i\s+(?:focus|work)\s+on|focus\s+on\s+(?:today|this\s+morning|now)|my\s+priorit(?:y|ies)|"
                   r"what(?:'s|\s+is)\s+on\s+my\s+plate|plan\s+(?:for\s+)?my\s+day|what\s+do\s+i\s+have\s+(?:on\s+)?today|"
                   r"what(?:'s|\s+is)\s+(?:urgent|important)\s+(?:for\s+me\s+)?today)\b", re.I)
AWAITING = re.compile(r"\b(?:who(?:'s|\s+is|\s+are)?\s+(?:still\s+)?(?:waiting|expecting)\s+(?:on|for)\s+(?:a\s+)?(?:reply|response|answer|me)|"
                      r"waiting\s+(?:on|for)\s+(?:a\s+|my\s+)?(?:reply|response|answer)\s+from\s+me|"
                      r"(?:messages?|chats?)\s+(?:that\s+)?i\s+(?:haven'?t|have\s+not|didn'?t|did\s+not|still\s+need\s+to|need\s+to)\s+"
                      r"(?:replied|reply|answered|answer|respond(?:ed)?)(?:\s+to)?|unanswered\s+(?:messages?|chats?)|"
                      r"(?:do\s+)?i\s+owe\s+(?:anyone\s+)?(?:a\s+)?(?:reply|response))\b", re.I)
PENDING = re.compile(r"\b(?:(?:pending|waiting|awaiting|needs?|queued)\b.{0,30}\b(?:my\s+)?(?:reviews?|approvals?|sign-?offs?|to\s+approve)|"
                     r"what\s+(?:do\s+)?i\s+(?:need|have)\s+to\s+(?:review|approve|sign\s*off)|"
                     r"(?:for|needs?)\s+my\s+(?:review|approval|sign-?off)|my\s+(?:pending\s+)?(?:reviews?|approvals?)\s+(?:queue|list))", re.I)
FREE = re.compile(r"\b(?:am\s+i|are\s+we|i'?m)\s+(?:free|available|busy)\b|\bdo\s+i\s+have\s+(?:any\s+)?(?:time|a\s+slot|free\s+time|space)\b|"
                  r"\bwhen\s+am\s+i\s+(?:free|available)\b|\b(?:find|any)\s+(?:a\s+)?free\s+(?:time|slots?)\s+(?:for\s+me|in\s+my\s+calendar)\b", re.I)
WHO = re.compile(r"^\s*(?:(?:please|pls|hey|so|and)\s+)?(?:(?:can|could)\s+you\s+tell\s+me\s+)?who\s+(?:is|was|'s)\s+"
                 r"(?!(?:waiting|free|available|busy|on|in|at|my|me|you|cosmo|this|that|the|a|an|responsible|attending|joining|going|"
                 r"mentioning|messaging|online|organi[sz]ing|leading|running|working|calling|presenting)\b)"
                 r"([A-Za-z][\w.'-]*(?:\s+[A-Za-z][\w.'-]*){0,3})\s*\??\s*$", re.I)
CI = re.compile(r"\b(?:why\s+(?:did|is|are|has)\s+(?:the\s+|my\s+|our\s+)?(?:gitlab\s+)?(?:pipelines?|ci|builds?|jobs?)(?:\s+\d+)?\s+"
                r"(?:fail(?:ed|ing)?|red|broken)|triage\s+(?:the\s+)?(?:failing\s+|failed\s+)?(?:pipelines?|ci|builds?|failures?)|"
                r"(?:failing|failed|broken)\s+(?:gitlab\s+)?(?:pipelines?|ci|builds?)\b.{0,30}\b(?:why|what|who|fix)|"
                r"what\s+(?:broke|is\s+breaking)\s+(?:the\s+)?(?:pipeline|build|ci))", re.I)
_PIPE_ID = re.compile(r"\bpipelines?\s*#?(\d{2,})\b", re.I)
_PART = re.compile(r"\b(morning|afternoon|evening)\b", re.I)
_DAY = re.compile(r"\b(?:today|tomorrow|day\s+after\s+tomorrow|(?:next\s+)?(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|"
                  r"\d{4}-\d{2}-\d{2}|\d{1,2}(?:st|nd|rd|th)?\s+[a-z]{3,9}|[a-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?)\b", re.I)
_WITH_PEOPLE = re.compile(r"\b(?:with|for\s+a\s+call\s+with|and)\s+[A-Z][a-z]+", re.U)


def who_name(q: str) -> str:
    """'who is Luis Ocla?' -> 'Luis Ocla' (a person question), else ''."""
    m = WHO.match(q or "")
    return m.group(1).strip() if m else ""


def which(q: str) -> str:
    t = q or ""
    if who_name(t):
        return "who"
    if CI.search(t):
        return "ci"
    if AWAITING.search(t):
        return "awaiting"
    if FREE.search(t) and not _WITH_PEOPLE.search(t):
        return "free"
    if _NAMES_A_DOC.search(t):
        return ""                                         # a document question that happens to say "review"
    if PENDING.search(t):
        return "pending"
    if FOCUS.search(t):
        return "focus"
    return ""


def steps(q: str, scope: str, step_cls: Any, today_iso: str = "", tomorrow_iso: str = "") -> list[Any]:
    kind = which(q)
    if scope not in ("all", "m365", "teams", "calendar") and not (kind == "ci" and scope == "gitlab"):
        return []
    S = step_cls
    if kind == "ci":
        m = _PIPE_ID.search(q or "")
        return [S("ops.ci_triage", {"pipeline_id": int(m.group(1))} if m else {},
                  "you asked why the pipeline failed: jobs, merge request, blocked WayPoint items, who can fix it")]
    if kind == "who":
        name = who_name(q)
        return [S("people.find", {"name": name}, "you asked who this person is: your organisation's directory first"),
                S("sharepoint.ask", {"question": (q or "").strip()[:400], "focus": name}, "then where your documents mention them")]
    if kind == "awaiting":
        return [S("teams.chats", {"awaiting": True, "days": 7}, "you asked who is waiting on a reply from you")]
    if kind == "free":
        from backend.aios import m365_people as mp

        day = _DAY.search(q or "")
        args: dict[str, Any] = {"day": day.group(0) if day else "today", "duration": mp.parse_duration(q or "") or 30}
        part = _PART.search(q or "")
        if part:
            args["part"] = part.group(1).lower()
        return [S("calendar.free_busy", args, "you asked whether you're free")]
    if kind == "pending":
        return [S("approvals.pending", {}, "changes waiting for your approval in Cosmo"),
                S("gitlab.list_mrs", {}, "open merge requests that may need your review"),
                S("waypoint.change_requests", {"limit": 10}, "WayPoint change requests that may need your sign-off")]
    if kind == "focus":
        out = []
        if today_iso and tomorrow_iso:
            out.append(S("calendar.meetings", {"when": "today", "start": today_iso, "end": tomorrow_iso}, "today's meetings"))
        out += [S("teams.chats", {"awaiting": True, "days": 3}, "people waiting on a reply from you"),
                S("teams.mentions", {"days": 1}, "who @mentioned you today"),
                S("approvals.pending", {}, "changes waiting for your approval"),
                S("gitlab.list_mrs", {}, "open merge requests")]
        return out
    return []
