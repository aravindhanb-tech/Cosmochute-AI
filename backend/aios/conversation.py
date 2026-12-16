"""Intent first: decide whether a message is conversation before any tool is considered.

Greetings, thanks, acknowledgements and questions about the assistant itself get a short, natural reply with
zero tool calls and no sources. A greeting followed by a real request ("hi, who mentioned me?") is not
conversation: the greeting is stripped and the request goes on to the agent.
"""

from __future__ import annotations

import random
import re
import time
from typing import Any

_GREET = r"(?:hi+|hello+|hey+|hiya|howdy|yo|good\s+(?:morning|afternoon|evening|day)|greetings|namaste)"
_LEAD = re.compile(rf"^\s*{_GREET}(?:\s+(?:there|cosmo|team|all))?[\s,!.:;-]*", re.I)
_KINDS: list[tuple[str, re.Pattern[str]]] = [
    ("greeting", re.compile(rf"^\s*{_GREET}(?:\s+(?:there|cosmo|team|all))?\s*[!.?]*\s*$", re.I)),
    ("thanks", re.compile(r"^\s*(?:thanks?(?:\s+(?:a\s+lot|so\s+much|you(?:\s+so\s+much)?))?|thank\s*you(?:\s+so\s+much)?|thx|ty|"
                          r"cheers|much\s+appreciated|appreciate\s+it)(?:\s+cosmo)?\s*[!.]*\s*$", re.I)),
    ("bye", re.compile(r"^\s*(?:bye|goodbye|see\s+(?:you|ya)(?:\s+later)?|later|good\s*night|ttyl|that'?s\s+all(?:\s+for\s+now)?)\s*[!.]*\s*$", re.I)),
    ("ack", re.compile(r"^\s*(?:ok(?:ay)?|k|cool|great|nice|awesome|perfect|got\s+it|sounds\s+good|sure|alright|noted|"
                       r"makes\s+sense|understood|good|fine|yes|no|nope|yep|yeah)\s*[!.]*\s*$", re.I)),
    ("how_are_you", re.compile(r"^\s*(?:how\s+are\s+you(?:\s+doing)?|how'?s\s+it\s+going|what'?s\s+up|sup)\s*[?!.]*\s*$", re.I)),
    ("about", re.compile(r"^\s*(?:who\s+are\s+you|what\s+are\s+you|what\s+can\s+you\s+do(?:\s+for\s+me)?|what\s+do\s+you\s+do|"
                         r"how\s+can\s+you\s+help(?:\s+me)?|help|help\s+me|what\s+should\s+i\s+ask(?:\s+you)?)\s*[?!.]*\s*$", re.I)),
]

_CAPABILITIES = ("I can look things up live in your connected apps, find and summarise documents, and help with "
                 "engineering work:\n"
                 "- **Meetings**: past or upcoming meetings, who attended, who booked time with you\n"
                 "- **Teams**: who mentioned you, messages from a teammate, what was said in a chat\n"
                 "- **Documents**: a short brief of any SharePoint file you can open, with section citations\n"
                 "- **GitHub**: open PRs and issues, a PR's changes checked against the linked requirements and specs, "
                 "bug diagnosis, and draft fix PRs\n"
                 "- **WayPoint**: requirements and change requests\n\n"
                 "Anything that changes something (merging, posting, publishing, approving) always waits for you to "
                 "review and approve it first.")


def _first_name(actor_id: str) -> str:
    try:
        from backend.aios import identity

        name = identity.resolve_principal(actor_id).display_name or ""
    except Exception:
        return ""
    first = name.split()[0] if name.split() else ""
    return first if first.isalpha() else ""


def strip_greeting(q: str) -> str:
    """'Hi, who mentioned me?' -> 'who mentioned me?'. Returns the message unchanged if it is only a greeting."""
    rest = _LEAD.sub("", q, count=1)
    return rest if rest.strip() and rest != q else q


def classify(q: str) -> str | None:
    text = (q or "").strip()
    if not text:
        return "empty"
    return next((kind for kind, rx in _KINDS if rx.match(text)), None)


def reply(kind: str, actor_id: str, scope: str = "all") -> str:
    name = _first_name(actor_id)
    hi = f"Hi {name}!" if name else "Hi!"
    app = {"teams": "Teams", "m365": "SharePoint", "github": "GitHub", "waypoint": "WayPoint"}.get(scope)
    if kind == "greeting":
        if app:
            return f"{hi} What would you like from {app}?"
        return f"{hi} " + random.choice(["What can I help you with today?", "How can I help?", "What are you working on?"])
    if kind == "thanks":
        return random.choice(["You're welcome!", "Happy to help!", "Anytime!"]) + " Anything else?"
    if kind == "bye":
        return "Talk soon!" + (f" 👋" if name else "")
    if kind == "ack":
        return "👍 Let me know if you need anything else."
    if kind == "how_are_you":
        return "Doing well, thanks for asking! What can I help you with?"
    if kind == "about":
        return _CAPABILITIES
    return "What would you like me to look into?"


def respond(actor_id: str, q: str, scope: str = "all") -> dict[str, Any] | None:
    """A conversational reply with zero tool calls, or None when the message needs data or an action."""
    kind = classify(q)
    if not kind:
        return None
    t0 = time.perf_counter()
    return {"type": "text", "special_state": None, "answer": reply(kind, actor_id, scope), "sources": [], "source_cards": [],
            "mode": "conversation", "data_mode": "", "recall_ms": round((time.perf_counter() - t0) * 1000, 1),
            "tier_hit": "conversation", "zero_llm_replay": True, "tokens_used": 0, "tool_calls": 0, "chained_plan": [],
            "tool_steps": [], "intent": "conversation"}


def clarify(scope: str) -> dict[str, Any]:
    """A request aimed at an app but with nothing specific to look up: ask instead of dumping data."""
    examples = {
        "teams": "who mentioned you this week, messages from a teammate, or what was said in a specific chat",
        "m365": "a brief of a specific document, or which files mention a topic",
        "github": "open PRs or issues, the changes in a PR, or a diagnosis of a failing issue",
        "gitlab": "open merge requests, a merge request's changes, failing pipelines, or GitLab issues",
        "waypoint": "a requirement by its ID, or a change request",
    }.get(scope, "your meetings, Teams messages, a document, GitHub or GitLab")
    return {"type": "text", "special_state": None, "answer": f"Sure, what would you like to know? For example: {examples}.",
            "sources": [], "source_cards": [], "mode": "conversation", "data_mode": "", "recall_ms": 0.0,
            "tier_hit": "conversation", "zero_llm_replay": True, "tokens_used": 0, "tool_calls": 0, "chained_plan": [],
            "tool_steps": [], "intent": "clarify"}
