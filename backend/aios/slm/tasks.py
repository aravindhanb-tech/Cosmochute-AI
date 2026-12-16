"""The four high-frequency SLM tasks, each with a deterministic fallback and a validator, so a missing,
slow or wrong small model can never change what the system does unsafely:

  correct(text)          grammar + domain cleanup; engineering IDs, repo names, tool names, URLs and quoted
                         text are locked and must survive byte-for-byte
  route(text, scope)     intent + tool routing; greetings / thanks are hard-wired to zero tool calls
  handoff(...)           see bus.py (schema-validated inter-agent envelopes)
  answer_restricted(...) restricted / export-controlled document Q&A inside our own boundary only
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from backend.aios.slm import runtime, schema

# ---------------------------------------------------------------- protected text

TOOL_NAMES = ["Microsoft 365", "Microsoft Teams", "SharePoint", "OneDrive", "Outlook", "GitHub", "GitHub Actions", "WayPoint",
              "Teams", "Bedrock", "Entra"]
_ID = re.compile(r"\b[A-Z]{2,8}(?:-[A-Z0-9]{1,10}){1,4}\b")
_REPO = re.compile(r"\b[\w.-]+/[\w.-]+\b")
_URL = re.compile(r"https?://\S+")
_QUOTED = re.compile(r"\"[^\"]{1,120}\"|“[^”]{1,120}”")
_MENTION = re.compile(r"@[\w.-]+")
_PRNUM = re.compile(r"(?:PR|pull request|issue)\s*#\d+", re.I)


def protected_spans(text: str) -> list[str]:
    found: list[str] = []
    for rx in (_URL, _QUOTED, _ID, _PRNUM, _MENTION, _REPO):
        for m in rx.finditer(text):
            v = m.group(0)
            if rx is _REPO and ("://" in v or v.count("/") != 1 or re.fullmatch(r"\d+/\d+", v)):
                continue
            if not any(v in f for f in found):
                found.append(v)
    for name in TOOL_NAMES:
        for m in re.finditer(rf"\b{re.escape(name)}\b", text):
            if not any(m.group(0) in f for f in found):
                found.append(m.group(0))
    return found


# ---------------------------------------------------------------- deterministic correction rules

_SPOKEN = [  # speech-to-text domain fixes (applied before protection, so the fixed form is then locked)
    (r"\bshare\s*point\b", "SharePoint"), (r"\bgit\s*hub\b", "GitHub"), (r"\bway\s*point\b", "WayPoint"),
    (r"\bone\s*drive\b", "OneDrive"), (r"\bmicrosoft\s+teams\b", "Microsoft Teams"), (r"\bms\s+teams\b", "Microsoft Teams"),
    (r"\b(in|on|from|to|via|my)\s+teams\b", r"\1 Teams"), (r"\bteams\s+(chat|chats|message|messages|channel|meeting)\b", r"Teams \1"),
    (r"\boutlook\b", "Outlook"), (r"\bgithub actions\b", "GitHub Actions"),
    (r"\b(?:c\s*r|see\s*are|c\.r\.)\s*[- ]?\s*(\d{1,5})\b", lambda m: f"CR-{m.group(1)}"),
    (r"\b(?:i\s*c\s*d|icd)\s*[- ]?\s*([a-z]{3,5})\s*[- ]?\s*(\d{1,4})\b", lambda m: f"ICD-{m.group(1).upper()}-{int(m.group(2)):03d}"),
    (r"\breq\s*[- ]?\s*(\d{1,6})\b", lambda m: f"REQ-{m.group(1)}"),
    (r"\b(?:pr|pull request)\s*(?:number\s*)?#?\s*(\d{1,6})\b", lambda m: f"PR #{m.group(1)}"),
]
_FILLERS = re.compile(r"(?:^|(?<=[\s,]))(?:um+|uh+|erm+|uhm+|hmm+|you know|i mean|basically|so yeah|okay so|ok so|like,)(?=[\s,.?!]|$)[,]?\s*",
                      re.I)
_WORDFIX = {"u": "you", "r": "are", "ur": "your", "pls": "please", "plz": "please", "wat": "what", "teh": "the", "dont": "don't",
            "doesnt": "doesn't", "cant": "can't", "wont": "won't", "isnt": "isn't", "whats": "what's", "im": "I'm", "ive": "I've",
            "recieve": "receive", "meetng": "meeting", "meating": "meeting", "meetinf": "meeting", "mesage": "message",
            "messsage": "message", "yesturday": "yesterday", "tommorow": "tomorrow", "tomorow": "tomorrow", "schedual": "schedule",
            "calender": "calendar", "documnet": "document", "requirment": "requirement", "attendies": "attendees"}
_GRAMMAR = [(r"\bwho\s+(mention|message|attend|book|join|approve|review|merge)\b(?!ed)", lambda m: f"who {m.group(1)}ed" if not m.group(1).endswith("e") else f"who {m.group(1)}d"),
            (r"\b(\w+)\s+\1\b", r"\1"), (r"\bi\b", "I"), (r"\s+([,.?!])", r"\1"), (r"\s{2,}", " ")]
_QUESTION = re.compile(r"^(who|what|when|where|why|how|which|is|are|was|were|can|could|do|does|did|will|would|should|has|have|any)\b", re.I)


def rules_correct(text: str) -> str:
    t = (text or "").strip()
    for rx, rep in _SPOKEN:
        t = re.sub(rx, rep, t, flags=re.I)
    prev = None
    while prev != t:
        prev = t
        t = _FILLERS.sub("", t).strip(" ,")
        t = re.sub(r"^(?:so|well|okay|ok|alright|right|hey cosmo|cosmo)\b[,]?\s+(?=\w)", "", t, flags=re.I)
    locked = protected_spans(t)
    t = " ".join(_WORDFIX.get(w.lower(), w) if w not in locked else w for w in t.split(" "))
    for rx, rep in _GRAMMAR:
        t = re.sub(rx, rep, t, flags=re.I if rx != r"\bi\b" else 0)
    t = t.strip()
    if t and t[0].islower() and not any(t.startswith(p) for p in locked):
        t = t[0].upper() + t[1:]
    if _QUESTION.match(t) and not t.endswith(("?", ".", "!")):
        t += "?"
    return t


_CORRECT_SYSTEM = ("You fix grammar and remove filler words in a request to an engineering assistant. Keep the meaning and "
                   "the wording otherwise. Tokens like ⟦0⟧ are locked: copy every one exactly once, unchanged. Do not answer "
                   "the request. Reply with the corrected request only.")


def correct(text: str, *, source: str = "typed") -> dict[str, Any]:
    """Corrected prompt plus a word-level change list for the Accept / Edit / Undo preview."""
    original = (text or "").strip()
    fixed = rules_correct(original)
    used = "rules"
    locked = protected_spans(fixed)
    if runtime.available() and original:
        masked = fixed
        for i, span in enumerate(locked):
            masked = masked.replace(span, f"⟦{i}⟧")
        try:
            r = runtime.complete(_CORRECT_SYSTEM, masked, max_tokens=min(400, 2 * len(masked.split()) + 40))
            cand = r.text.strip().strip('"')
            ok = all(cand.count(f"⟦{i}⟧") == 1 for i in range(len(locked))) and "⟦" not in re.sub(r"⟦\d+⟧", "", cand)
            ratio = len(cand) / max(1, len(masked))
            if ok and 0.5 <= ratio <= 1.6 and not set(_ID.findall(cand)) - set(_ID.findall(masked)):
                for i, span in enumerate(locked):
                    cand = cand.replace(f"⟦{i}⟧", span)
                fixed, used = cand, "slm"
        except runtime.SLMUnavailable:
            pass
    missing = [p for p in protected_spans(rules_correct(original)) if p not in fixed]
    if missing:   # final guard: never lose a locked token
        fixed, used = rules_correct(original), "rules"
    a, b = original.split(), fixed.split()
    changes = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if op != "equal":
            changes.append({"from": " ".join(a[i1:i2]), "to": " ".join(b[j1:j2]), "kind": op})
    return {"original": original, "corrected": fixed, "changed": fixed != original, "trivial": _trivial(original, fixed),
            "changes": changes[:30], "protected": protected_spans(fixed), "source": used, "input": source}


def _trivial(a: str, b: str) -> bool:
    """Only case / trailing punctuation differ: send straight away, no preview needed."""
    norm = lambda s: re.sub(r"[?.!\s]+$", "", s).lower()  # noqa: E731
    return norm(a) == norm(b)


# ---------------------------------------------------------------- intent + tool routing

ROUTE_SCHEMA = {"type": "object", "required": ["route", "tools", "confidence"], "additionalProperties": False,
                "properties": {"route": {"type": "string", "enum": ["conversation", "live", "documents", "action", "clarify"]},
                               "tools": {"type": "array", "maxItems": 3, "items": {"type": "string", "maxLength": 60}},
                               "confidence": {"type": "number"}}}
_ROUTE_SYSTEM = ("Classify a request to a company assistant. Routes: conversation (greetings, thanks, small talk: no tools), "
                 "live (read live data with tools), documents (answer from released documents), action (draft or change "
                 "something), clarify (too vague). Only use tool names from the list. Reply with JSON: "
                 '{"route": ..., "tools": [...], "confidence": 0..1}. Tools: ')
CONFIDENT = 0.6


def deterministic_route(text: str, scope: str = "all") -> dict[str, Any]:
    from backend.aios import agent, conversation

    if conversation.classify(conversation.strip_greeting(text)) is not None:
        return {"route": "conversation", "tools": [], "confidence": 1.0, "source": "rules"}
    steps, actions = agent.plan(text, scope)
    if actions:
        return {"route": "action", "tools": [a[0] for a in actions], "confidence": 0.9, "source": "rules"}
    if steps:
        return {"route": "live", "tools": [s.tool for s in steps], "confidence": 0.9, "source": "rules"}
    if scope in ("teams", "github", "waypoint"):
        return {"route": "clarify", "tools": [], "confidence": 0.5, "source": "rules"}
    return {"route": "documents", "tools": ["index.answer"], "confidence": 0.5, "source": "rules"}


def route(text: str, scope: str = "all") -> dict[str, Any]:
    """Route a request. Rules first for the hard cases; the SLM only for what rules leave open; its answer is
    schema-checked and its tools must be real READ tools, else the rules' answer stands."""
    from backend.aios import gate, model_router

    det = deterministic_route(text, scope)
    if det["route"] == "conversation" or det["confidence"] >= 0.9 or not runtime.available():
        return det
    read_tools = sorted(n for n, t in gate.REGISTRY.items() if t.tier.value == "READ" and not n.startswith("test."))
    try:
        r = runtime.complete(_ROUTE_SYSTEM + ", ".join(read_tools), text, max_tokens=80, json_mode=True)
        out = runtime.parse_json(r.text)
    except (runtime.SLMUnavailable, ValueError):
        return det
    if not schema.valid(out, ROUTE_SCHEMA) or any(t not in read_tools for t in out["tools"]):
        return det
    if out["route"] == "conversation" and det["route"] != "conversation":
        return det          # the SLM may not silence a real request
    conf = float(r.confidence if r.confidence is not None else out["confidence"])
    task_route = model_router.route_task("routing", "general", conf)
    return {**out, "confidence": conf, "source": "slm", "escalate": task_route.provider == "bedrock"}


# ---------------------------------------------------------------- restricted document Q&A (inside the boundary)

_RESTRICTED_SYSTEM = ("Answer the question using only the numbered passages. Cite every sentence with [n]. If the passages "
                      "do not answer it, reply exactly: NOT IN SOURCES.")


def answer_restricted(question: str, passages: list[tuple[int, str]]) -> str | None:
    """SLM synthesis over restricted passages; None unless every citation is one of the given passages."""
    if not runtime.available() or not passages:
        return None
    ctx = "\n".join(f"[{n}] {t[:1200]}" for n, t in passages)
    try:
        r = runtime.complete(_RESTRICTED_SYSTEM, f"Passages:\n{ctx}\n\nQuestion: {question}", max_tokens=300)
    except runtime.SLMUnavailable:
        return None
    text = r.text.strip()
    used = {int(x) for x in re.findall(r"\[(\d+)\]", text)}
    if "NOT IN SOURCES" in text or not used or not used <= {n for n, _ in passages}:
        return None
    return text
