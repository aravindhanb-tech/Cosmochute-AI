"""Action planner: send a Teams message, send / share a file, upload a file and give people access, book a meeting.

Which action it is comes from the semantic router (ml.intent, trained on example requests), not from trigger words.
The arguments are then read from the sentence's structure: who (the words after the verb or after "to" / "with",
up to the next grammatical word), what to say ("saying ...", "that ...", ": ...", a quoted text), and which file
(a quoted or full file name, the words between the verb and "to"/"with", or "this document" = the one this chat has
open). A pronoun ("send her a message") is the person this conversation is about.

Every action here is a WRITE: it is only staged, shown to the person, and runs after they approve it. One action per
turn: "check when B is free, book a meeting with B and send B a message" is one booking whose approval also sends
the Teams message, after the free/busy read.
"""

from __future__ import annotations

import re
from typing import Any

ACTION_TOOL = {"send_message": "teams.send_message", "share_file": "teams.send_message", "upload_file": "sharepoint.upload_share",
               "schedule_meeting": "calendar.book_meeting"}

# grammatical words that end a name (not domain keywords): what follows a person's name in a request
_END = (r"that|saying|says|say|to|about|regarding|re|on|in|at|for|with|and|but|if|whether|know|asking|ask|telling|tell|"
        r"the|a|an|this|these|those|my|our|your|his|her|their|it|today|tomorrow|tonight|now|please|via|by|from|when|"
        r"once|after|before|so|as|is|are|was|will|can|could|should|has|have|had|give|send|share|upload|book|schedule|"
        r"message|access|free|busy|available|hours|slots?|calendar|teams|sharepoint|onedrive|chat|he|she|they|we|i|also|too|then")
_NAME = rf"((?:(?!(?:{_END})\b)[A-Za-z][\w'.-]*)(?:\s+(?!(?:{_END})\b)[A-Za-z][\w'.-]*){{0,2}})"
_PRON = re.compile(r"^(?:him|her|them|he|she|they)$", re.I)
_SELF = {"me", "myself", "us", "i", "you", "everyone", "all", "someone", "anyone", "team"}


_ASKING = re.compile(r"\s*(?:who|what|which|when|where|why|how|did|does|do\s+i|has|have|had|was|were|is|are|show|list|any|"
                     r"tell\s+me\s+(?:who|what|when|which|about))\b", re.I)
_POLITE = re.compile(r"\b(?:can|could|would|will)\s+you\b|\bplease\b", re.I)


def _clean(names: list[str]) -> list[str]:
    out = []
    for n in names:
        n = n.strip(" '\".,!?:;")
        if n and n.lower() not in _SELF:
            out.append(n if any(c.isupper() for c in n) else n.title() if not _PRON.match(n) else n.lower())
    return list(dict.fromkeys(out))


def _split(raw: str) -> list[str]:
    return [x for x in re.split(r"\s*(?:,|\band\b|&)\s*", raw) if x.strip()]


def recipients(q: str) -> list[str]:
    """The people a message, file or upload goes to."""
    from backend.aios import agent

    rx = [rf"\b(?:message|msg|text|ping|dm|tell|inform|remind|ask|let|notify|email|give|send|forward|assign|reply\s+to|write\s+to)\s+"
          rf"((?:{_NAME[1:-1]})(?:\s*(?:,|and|&)\s*(?:{_NAME[1:-1]}))*)",
          rf"\b(?:to|with|cc)\s+((?:{_NAME[1:-1]})(?:\s*(?:,|and|&)\s*(?:{_NAME[1:-1]}))*)"]
    for r in rx:
        for m in re.finditer(r, q, re.I):
            names = [n for n in _clean(_split(m.group(1))) if not agent.time_args(n) and not agent._day_text(n)]
            names = [n for n in names if not re.fullmatch(r"(?:teams|sharepoint|onedrive|outlook|chat|message|messages|note|text|"
                                                          r"file|files|document|documents|it|them\s+on)", n, re.I)]
            if names:
                return _resolve_pronouns(names, q)[:10]
    return []


_NOT_PERSON = {"teams", "sharepoint", "onedrive", "outlook", "chat", "message", "messages", "note", "text", "file", "files",
               "document", "documents", "meeting", "a", "the"}


def _resolve_pronouns(names: list[str], q: str) -> list[str]:
    """"book a meeting with Amit ... send him a message": him = Amit. A pronoun nobody was named for stays a pronoun
    (the preview then asks who it is): it is never matched against the directory."""
    if not any(_PRON.match(n) for n in names):
        return names
    from backend.aios import agent

    named = []
    pats = (rf"\b(?:meeting|call|sync|catch\s*-?up|session|1:1|chat|invite|share\w*)\s+(?:\w+\s+){{0,3}}?with\s+{_NAME}",
            rf"\b(?:send|message|text|ping|email|forward)\s+(?:\w+\s+){{0,3}}?to\s+{_NAME}",
            rf"\b(?:check|is|when\s+is|see\s+if|find\s+when)\s+(?:if\s+|whether\s+)?{_NAME}(?:'s)?\s+(?:is\s+)?(?:free|busy|availab\w*)",
            rf"\b(?:invite|tell|ask|ping|message|text)\s+{_NAME}")
    for m in (m for rx in pats for m in re.finditer(rx, q, re.I)):
        for n in _clean(_split(m.group(1))):
            if not _PRON.match(n) and not agent.time_args(n) and not agent._day_text(n) and n.lower() not in _NOT_PERSON:
                named.append(n)
    named = list(dict.fromkeys(named))
    out: list[str] = []
    for n in names:
        out += (named if _PRON.match(n) and named else [n])
    return list(dict.fromkeys(out))


def clauses(q: str) -> list[str]:
    """One request can hold several: "Book a meeting with Amit in 30 mins. Send him a message that ..." """
    parts = re.split(r"(?<=[.!?;])\s+|\s+(?:and\s+)?then\s+|\s+and\s+(?:also\s+)?(?=(?:send|message|ping|text|tell|notify|let|book|"
                     r"schedule|share|upload)\b)", q or "", flags=re.I)
    return [x.strip() for x in parts if x and x.strip()]


_ADVERB = {"also", "always", "never", "just", "still", "really", "already", "actually", "probably", "not", "now", "only"}
_IRREG = {"is": "are", "was": "were", "has": "have", "does": "do", "doesn't": "don't", "isn't": "aren't", "wasn't": "weren't",
          "hasn't": "haven't"}


def to_you(body: str) -> str:
    """A message written to someone about themselves: "he is not invited" -> "you are not invited"."""
    def verb(w: str) -> str:
        lw = w.lower()
        if lw in _IRREG:
            return _IRREG[lw]
        if lw in _ADVERB or len(lw) < 3 or not lw.endswith("s") or lw.endswith("ss"):
            return w
        if lw.endswith("ies"):
            return w[:-3] + "y"
        if re.search(r"(?:sh|ch|x|zz|o)es$", lw):
            return w[:-2]
        return w[:-1]

    def subj(m: re.Match) -> str:
        words = m.group(2).split(" ")
        i = 1 if words[0].lower() in _ADVERB and len(words) > 1 else 0     # "he actually is" -> "you actually are"
        words[i] = verb(words[i])
        return ("You" if m.group(1)[0].isupper() else "you") + " " + " ".join(words)

    t = re.sub(r"\b(?:he|she)'s\b", "you're", body, flags=re.I)
    t = re.sub(r"\b(he|she)\s+(\S.*)$", subj, t, flags=re.I)
    t = re.sub(r"\b(?:himself|herself)\b", "yourself", t, flags=re.I)
    t = re.sub(r"\bhis\b", "your", t, flags=re.I)
    t = re.sub(r"\bher\b(?=\s+(?!to\b|for\b|about\b|at\b|on\b|in\b|with\b|and\b)[a-z])", "your", t, flags=re.I)
    t = re.sub(r"\b(?:him|her)\b", "you", t, flags=re.I)
    return t[:1].upper() + t[1:]


def message_text(q: str) -> str:
    m = re.search(r"[\"“']([^\"”']{2,500})[\"”']", q)
    if m:
        return m.group(1).strip()
    for r, fmt in ((r"\b(?:saying|that\s+says|to\s+say|says)\s*:?\s+(.+)$", "{}"), (r":\s*(.+)$", "{}"),
                   (r"\blet\s+\S+(?:\s+\S+)?\s+know\s+(?:that\s+)?(.+)$", "{}"),
                   (r"\b(?:ask|asking)\s+(?:\S+\s+){0,2}?(?:if|whether)\s+(.+)$", "{}?"),
                   (r"\bremind\s+(?:\S+\s+){0,2}?to\s+(.+)$", "Reminder: {}"),
                   (r"\b(?:tell|inform|message|text|ping|notify)\s+(?:\S+\s+){0,2}?(?:on\s+teams\s+)?that\s+(.+)$", "{}"),
                   (r"\btell\s+[A-Za-z][\w'.-]*\s+(?!that\b)(?:the|my|our|i|we|it)\b(.+)$", None)):
        m = re.search(r, q, re.I)
        if m:
            if fmt is None:                                           # "tell sam the meeting moved" -> "the meeting moved"
                start = m.start(1) - len(re.search(r"(\w+)\s*$", q[:m.start(1)]).group(1))
                body = q[start:].strip()
            else:
                body = fmt.format(m.group(1).strip().rstrip("?.!"))
                if fmt == "{}?":                                      # "ask sam if he reviewed it" -> "You reviewed it?"
                    body = re.sub(r"^(?:he|she|they)\b", "you", body, flags=re.I)
                    body = re.sub(r"\b(?:his|her|their)\b", "your", body, flags=re.I)
            body = re.sub(r"\s+on\s+teams$", "", body, flags=re.I).strip()
            if fmt == "{}" and re.match(r"(?:he|she|his|her)\b", body, re.I) and len(recipients(q)) == 1:
                body = to_you(body)        # "send him a message that he is not invited" is said to him: "You are not invited"
            return body[:1].upper() + body[1:]
    return ""


def file_names(q: str, state: dict[str, Any] | None) -> list[str]:
    """Which files: a full file name, the words naming a document, or the document this chat has open."""
    from backend.aios import doc_files, session_state

    fn = doc_files.filename_in(q)
    if fn:
        return [fn]
    if re.search(r"\b(?:this|that|the\s+same|it)\b(?:\s+(?:document|doc|file|pdf|report|spec|deck|sheet))?\b", q, re.I) \
            and not re.search(r"\b(?:the|a)\s+\w+(?:\s+\w+){0,4}\s+(?:document|doc|file|pdf|report|spec|plan|handbook|icd)\b", q, re.I):
        lock = session_state.doc_lock(state or {})
        if lock and str(lock.get("ref", "")).startswith("m365:"):
            return [str(lock["ref"])]
    m = (re.search(r"\b(?:send|share|forward|give|attach)\s+(?:\S+\s+)?(?:the|my|our|this|that)\s+(.+?)\s+(?:to|with)\b", q, re.I)
         or re.search(r"\b(?:send|give|forward)\s+\S+(?:\s+\S+)?\s+(?:the|my|our)\s+(.+?)(?:\s+(?:on|via|in)\s+teams)?\s*[?.!]*$", q, re.I))
    if m:
        name = re.sub(r"\b(?:latest|file|files|document|doc|pdf)\b", " ", m.group(1), flags=re.I).strip()
        name = re.sub(r"\s+", " ", name)
        if len(name) >= 3:
            return [name]
    return []


def _clause_wants_message(q: str) -> bool:
    return bool(re.search(r"\band\s+(?:also\s+)?(?:send|message|ping|text|tell|notify|let)\b.{0,40}\b(?:message|know|note|him|her|them|"
                          r"text|teams)\b|\bsend\s+(?:the|a)\s+message\s+also\b|\balso\s+(?:send|message)\b", q, re.I))


def steps(q: str, state: dict[str, Any] | None, step_cls: Any, attachments: list[dict[str, Any]] | None = None) -> list[Any]:
    from backend.aios.ml import intent

    if _ASKING.match(q or "") and not _POLITE.search(q or ""):
        return []           # "who booked a meeting with me?", "show my invites": a question about what exists, never an action
    r = intent.route(q)
    parts = clauses(q)
    kinds = [x.name for x in (intent.route(c) for c in parts) if x.confident and x.name in intent.ACTIONS]
    if not (r.confident and r.name in intent.ACTIONS) and not kinds:
        return []
    name = "schedule_meeting" if "schedule_meeting" in kinds else (r.name if r.confident and r.name in intent.ACTIONS else kinds[0])
    S, why = step_cls, f"understood as: {name.replace('_', ' ')}"
    people = recipients(q)
    if name == "schedule_meeting":                 # one booking; a message asked for in another clause goes with its approval
        return _meeting(q, people, S, [c for c in parts if len(parts) > 1 and intent.route(c).name in ("send_message", "share_file")])
    if name == "upload_file" or (attachments and name == "share_file"):
        args = {"uploads": list(attachments or []), "share_with": people}
        text = message_text(q)
        if text:
            args["text"] = text
        return [S("sharepoint.upload_share", args, why)]
    args: dict[str, Any] = {"to": people}
    text = message_text(q)
    files = file_names(q, state) if name == "share_file" else []
    if text:
        args["text"] = text
    if files:
        args["files"] = files
    if attachments:
        args["uploads"] = list(attachments)
    return [S("teams.send_message", args, why)]


def _meeting(q: str, people: list[str], S: Any, msg_clauses: list[str] | None = None) -> list[Any]:
    from backend.aios import agent, m365_people as mp

    book_q = next((c for c in clauses(q) if re.search(r"\b(?:book|schedule|set\s+up|arrange|meeting|call)\b", c, re.I)
                   and c not in (msg_clauses or [])), q) if msg_clauses else q
    names = _resolve_pronouns(agent.names_arg(book_q) or people, q)
    names = [n for n in names if not re.search(r"\b(?:message|teams|meeting)\b", n, re.I)] or names
    if not names or all(_PRON.match(n) for n in names):        # "check Janhavi's free hours ... book a meeting with her"
        m = re.search(rf"\b(?:check|is|when\s+is|see\s+if|find\s+when)\s+(?:if\s+|whether\s+)?{_NAME}(?:'s)?\s+"
                      r"(?:is\s+)?(?:free|busy|availab\w*)", q, re.I)
        if m:
            names = _clean([m.group(1)])
    sub = re.search(r"\b(?:about|regarding|re:|titled|called|to\s+discuss|discuss(?:\s+about)?|on\s+the\s+topic\s+of)\s+[\"“']?(.+?)[\"”']?"
                    r"(?=\s+(?:with|on|at|for|tomorrow|today|next|this|and\s+(?:also\s+)?(?:send|message|ping|tell|let|notify))\b|"
                    r"\s*[?.!,]*$)", q, re.I)
    subject = re.sub(r"^(?:about\s+)?(?:the\s+)?", "", sub.group(1).strip(), flags=re.I) if sub else ""
    day = agent._day_text(book_q)
    rel = re.search(r"\b(?:in|after|within)\s+(?:about\s+|the\s+next\s+)?(\d{1,3}|an?|one|half\s+an?)\s*(min(?:ute)?s?|hours?|hrs?)\b|"
                    r"\b(\d{1,3})\s*(min(?:ute)?s?|hours?|hrs?)\s+from\s+now\b", book_q, re.I)
    in_min = 0
    if rel:
        n_txt, unit = (rel.group(1), rel.group(2)) if rel.group(1) else (rel.group(3), rel.group(4))
        half = n_txt.lower().startswith("half")
        n = 30 if half else 1 if n_txt.lower() in ("a", "an", "one") else int(n_txt)
        in_min = n if half or not unit.lower().startswith("h") else n * 60
    dur_q = book_q[:rel.start()] + book_q[rel.end():] if rel else book_q
    args = {"attendees": _clean(names), "day": day, "time": agent._time_text(book_q), "duration": mp.parse_duration(dur_q) or 30,
            "in_minutes": in_min,
            "online": True if re.search(r"\b(?:teams|online|video|virtual|remote|call)\b", q, re.I) or _clause_wants_message(q) else False,
            "subject": subject}
    if _clause_wants_message(q) or msg_clauses:
        args["notify_chat"] = True
        src = msg_clauses[-1] if msg_clauses else re.split(r"\band\s+(?:also\s+)?(?=send|message|ping|tell|let|notify)", q, flags=re.I)[-1]
        text = message_text(src)
        if text:
            args["notify_text"] = text
    args = {k: v for k, v in args.items() if v not in ("", [], None, 0)} | {"online": args["online"]}
    out = []
    if re.search(r"\b(?:free|busy|availab\w*|open\s+slots?|free\s+(?:hours|time|slots?))\b", q, re.I) and args.get("attendees"):
        out.append(S("calendar.free_busy", {"people": args["attendees"], "day": day or "today", "duration": args["duration"]},
                     "check when they are free first"))
        args.setdefault("day", day or "today")
    out.append(S("calendar.book_meeting", args, "you asked to book a meeting"))
    return out
