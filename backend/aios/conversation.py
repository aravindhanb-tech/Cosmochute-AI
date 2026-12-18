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
_FILLER = r"(?:(?:so|ok(?:ay)?|actually|um+|well|then|but|and|cosmo|please|pls|plz|bro|buddy)[\s,!.]+)*"
_YOU = r"(?:you|u|ya|cosmo|this\s+(?:assistant|app|bot|tool|thing))"
_LEAD = re.compile(rf"^\s*{_GREET}(?:\s+(?:there|cosmo|team|all))?[\s,!.:;-]*", re.I)
_KINDS: list[tuple[str, re.Pattern[str]]] = [
    ("greeting", re.compile(rf"^\s*{_GREET}(?:\s+(?:there|cosmo|team|all))?\s*[!.?]*\s*$", re.I)),
    ("thanks", re.compile(r"^\s*(?:thanks?(?:\s+(?:a\s+lot|so\s+much|you(?:\s+so\s+much)?))?|thank\s*you(?:\s+so\s+much)?|thx|ty|"
                          r"cheers|much\s+appreciated|appreciate\s+it)(?:\s+cosmo)?\s*[!.]*\s*$", re.I)),
    ("bye", re.compile(r"^\s*(?:bye|goodbye|see\s+(?:you|ya)(?:\s+later)?|later|good\s*night|ttyl|that'?s\s+all(?:\s+for\s+now)?)\s*[!.]*\s*$", re.I)),
    ("ack", re.compile(r"^\s*(?:ok(?:ay)?|k|cool|great|nice|awesome|perfect|got\s+it|sounds\s+good|sure|alright|noted|"
                       r"makes\s+sense|understood|good|fine|yes|no|nope|yep|yeah)\s*[!.]*\s*$", re.I)),
    ("how_are_you", re.compile(r"^\s*(?:how\s+are\s+you(?:\s+doing)?|how'?s\s+it\s+going|what'?s\s+up|sup)\s*[?!.]*\s*$", re.I)),
    # "actually what u do ?", "so what are you for", "what is cosmo": casual lead words and "u" for "you" included
    ("about", re.compile(rf"^\s*{_FILLER}(?:"
                         rf"what\s+(?:(?:do|can|could|will|should)\s+)?{_YOU}\s+(?:do|help(?:\s+(?:me\s+)?with)?|answer)"
                         rf"|what\s+(?:is|are|r)\s+{_YOU}(?:\s+for)?|who\s+(?:are|r)\s+{_YOU}"
                         rf"|what(?:'s|\s+is)\s+(?:your\s+(?:job|purpose|role)|cosmo(?:\s+assistant)?)"
                         rf"|how\s+(?:can|do|could)\s+{_YOU}\s+help(?:\s+me)?|how\s+(?:do\s+i|to)\s+use\s+{_YOU}"
                         rf"|what\s+(?:can|should|do)\s+i\s+ask(?:\s+{_YOU})?|(?:what\s+are\s+)?your\s+(?:features|capabilities|skills)"
                         rf"|help(?:\s+me)?)\s*(?:here|for\s+me|exactly|now|today)?\s*[?!.]*\s*$", re.I)),
]

_CAPABILITIES = ("I'm Cosmo, your work assistant. I read your connected work apps live, with your own sign-in, and "
                 "answer from what's there, with a link to the source:\n"
                 "- **Meetings and calendar**: what's next, who's attending, the agenda, how to prepare, and when you're free\n"
                 "- **Teams**: who messaged or @mentioned you, what was said in a chat, and who's waiting on a reply\n"
                 "- **SharePoint and OneDrive**: find a document, files shared with you, and what a document says, with citations\n"
                 "- **WayPoint**: requirements, projects and change requests\n"
                 "- **GitLab**: merge requests, issues and pipelines\n\n"
                 "Anything that changes something (booking a meeting, merging, approving) always waits for you to review "
                 "and approve it first.\n\n"
                 "Try: “What should I focus on today?”, “Prepare me for my next meeting” or “Who is waiting on a reply from me?”")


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
