"""Arbiter: when more than one app could answer a question, pick the one the question is most specifically about.

Idea taken from the rule-based PyBot design (every module proposes, one arbiter chooses, a specialist beats a
generalist, a module that fails is skipped and a turn never fails). Cosmo's rule planner tries its routers in a fixed
order and the first match wins, so a word such as "requirements" or "messages" can send a question to the wrong app
even when the question names a document, a merge request or a change request. The arbiter scores what the question
says about each app:

    3  names one specific object the app owns      the Working on the Boundaries document, MR !7, CR-12, KR-MECH-015
    2  names the app itself                         "in WayPoint", "on Teams", "my calendar", "in SharePoint"
    1  only shares a topic word with it             requirements, messages, meetings (the planner's own rules)

and overrides the planner only when another app has a claim of level 2 or more that is strictly stronger than the
claim of the app the planner chose, and that app's own router proposes steps. Equal claims keep the planner's choice
(its order is the tie-break). Every decision is returned for the run's trace, so "why did it look there" can be
answered. No model, no data and no names: only the wording of the question.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

APPS = ("documents", "calendar", "teams", "waypoint", "gitlab")

_DOC_NOUN = r"(?:document|doc|pdf|file|report|paper|spec(?:ification)?|handbook|thesis|policy|presentation|deck|spreadsheet|sheet)"
_NAMED = {
    "documents": [
        re.compile(r"\b[\w&'’()-]+\.(?:pdf|docx?|xlsx?|pptx?|md|txt|csv)\b", re.I),
        re.compile(r"\b(?:the|this|that|my|our)\s+(?!(?:latest|last|recent|new|shared)\b)[\w&'’.-]+(?:\s+[\w&'’.-]+){0,7}\s+"
                   + _DOC_NOUN + r"\b", re.I),
    ],
    "calendar": [
        re.compile(r"\bmeeting\s+[\"“][^\"”]{3,}[\"”]", re.I),
        re.compile(r"[\"“][^\"”]{3,}[\"”]\s+meeting\b", re.I),
        re.compile(r"\b(?:my\s+)?(?:next|upcoming)\s+meeting\b", re.I),
    ],
    "gitlab": [
        re.compile(r"(?:\bMR\s*!?\s*|![\s]?|\bmerge\s+request\s+#?)\d+\b", re.I),
        re.compile(r"\bissue\s+#\d+\b", re.I),
    ],
    "waypoint": [
        re.compile(r"\b(?:CR|REQ)-?\d+\b"),
        re.compile(r"\b[A-Z]{2,}-[A-Z]{2,}-\d{2,}\b"),
    ],
    "teams": [],
}
_APP_NAMED = {
    "documents": re.compile(r"\b(?:share\s*point|one\s*drive)\b", re.I),
    "calendar": re.compile(r"\b(?:calendar|outlook)\b", re.I),
    "teams": re.compile(r"\b(?:ms\s+)?teams\b(?!\s+meeting)", re.I),
    "waypoint": re.compile(r"\bway\s*point\b", re.I),
    "gitlab": re.compile(r"\b(?:git\s*lab|git\s*hub)\b", re.I),
}
# Words that make a document-shaped phrase about something else ("the Teams file" is still a file; "the meeting
# document" is a document). Only phrases that are plainly about people or time are left out.
_NOT_A_DOC_NAME = re.compile(r"^(?:the|this|that|my|our)\s+(?:same|other|first|second|next|previous)\s+" + _DOC_NOUN + r"$", re.I)


def app_of(tool: str) -> str:
    head = tool.split(".", 1)[0]
    return {"sharepoint": "documents", "documents": "documents", "index": "documents", "m365": "documents",
            "calendar": "calendar", "teams": "teams", "chat": "teams", "waypoint": "waypoint",
            "github": "gitlab", "gitlab": "gitlab"}.get(head, head)


def claims(q: str) -> dict[str, tuple[int, str]]:
    """{app: (level, why)} for every app the question says something specific about."""
    out: dict[str, tuple[int, str]] = {}
    text = q or ""
    for app in APPS:
        for rx in _NAMED.get(app, []):
            m = rx.search(text)
            if m and not (app == "documents" and _NOT_A_DOC_NAME.match(m.group(0).strip())):
                out[app] = (3, f"names {m.group(0).strip()!r}")
                break
        if app not in out and _APP_NAMED[app].search(text):
            out[app] = (2, f"names {_APP_NAMED[app].search(text).group(0)!r}")
    return out


@dataclass
class Decision:
    chosen_app: str
    overridden: bool
    claims: dict[str, tuple[int, str]] = field(default_factory=dict)
    proposals: dict[str, int] = field(default_factory=dict)
    why: str = ""

    def trace(self) -> dict[str, Any]:
        return {"chosen_app": self.chosen_app, "overridden": self.overridden, "why": self.why,
                "claims": {a: {"level": lv, "why": w} for a, (lv, w) in self.claims.items()},
                "proposals": self.proposals}


def choose(q: str, steps: list[Any], proposers: dict[str, Callable[[], list[Any]]]) -> tuple[list[Any], Decision | None]:
    """Keep the planner's steps unless another app has a strictly stronger claim (2+) and proposes steps of its own.
    A proposer that raises is skipped. Returns (steps, decision); decision is None when there was nothing to weigh."""
    cl = claims(q)
    if not cl:
        return steps, None
    apps = [app_of(s.tool) for s in steps]
    current = apps[0] if apps else ""
    cur_level = max((cl.get(a, (0, ""))[0] for a in set(apps)), default=0)
    best = sorted(((lv, a) for a, (lv, _w) in cl.items() if a not in apps), key=lambda x: (-x[0], APPS.index(x[1])))
    proposals: dict[str, int] = {}
    for level, app in best:
        if level < 2 or level <= cur_level:
            break
        try:
            alt = [s for s in (proposers.get(app, lambda: [])() or []) if app_of(s.tool) == app]
        except Exception:                                   # a router that fails is skipped; the turn goes on
            alt = []
        proposals[app] = len(alt)
        if alt:
            why = (f"the question {cl[app][1]} ({app}), which is more specific than "
                   + (f"what sent it to {current}" if current else "the planner's rules"))
            return alt, Decision(app, True, cl, proposals, why)
    return steps, Decision(current, False, cl, proposals,
                           "the planner's choice matches the most specific thing the question names" if steps else "no app proposed steps")


_STOP = {"the", "this", "that", "my", "our", "a", "an", "of", "on", "and", "for", "to", "in", "with"}


def document_name(q: str) -> str:
    """The words of a document named in the question ("the Rover design thesis" -> "rover design"), or ""."""
    for rx in _NAMED["documents"]:
        m = rx.search(q or "")
        if m and not _NOT_A_DOC_NAME.match(m.group(0).strip()):
            words = re.findall(r"[a-z0-9]+", m.group(0).lower())
            words = [w for w in words if w not in _STOP and not re.fullmatch(_DOC_NOUN + "s?", w)
                     and w not in ("pdf", "docx", "doc", "xlsx", "xls", "pptx", "md", "txt", "csv")]
            return " ".join(words)
    return ""


def same_document(named: str, file_name: str) -> bool:
    """Most of the named words appear in the file's name (CamelCase, underscores and hyphens split)."""
    words = [w for w in named.split() if len(w) > 2]
    if not words:
        return True
    flat = re.sub(r"([a-z])([A-Z])", r"\1 \2", file_name or "").lower()
    have = set(re.findall(r"[a-z0-9]+", flat))
    return sum(w in have for w in words) * 2 > len(words)          # more than half: one shared word such as "design" is not enough
