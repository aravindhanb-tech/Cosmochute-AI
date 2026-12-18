"""Scrubbing: only a scrubbed intent and allow-listed arguments ever reach procedure extraction.

Removed: emails, GUIDs / object ids, session and approval ids, tokens, URLs, local paths, quoted text,
dates, and any free-text argument (names, topics, chat names), which become slots ({person}, {topic}...).
Raw tool results and file contents are never stored: only counts and hashed object references.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

# argument values that are safe to keep as constants of a procedure (no personal data, no content)
CONST_ARGS = {"days", "days_back", "days_ahead", "when", "limit", "state", "points", "max_chats", "max_teams",
              "max_channels", "kind", "sources", "include_drafts", "attendance", "booked_by_others"}
# arguments that carry what this particular question was about: stored only as slot names
SLOT_ARGS = {"person": "{person}", "channel": "{place}", "chat": "{place}", "topic": "{topic}", "query": "{subject}",
             "start": "{window}", "end": "{window}", "question": "{question}", "name": "{document}", "focus": "{topic}",
             "number": "{number}", "pr": "{number}", "req_id": "{id}", "cr_id": "{id}", "drive_id": "{document}",
             "item_id": "{document}", "file": "{document}", "event_id": "{item}", "ref": "{item}", "id": "{item}",
             "message_id": "{item}", "chat_id": "{place}", "attendees": "{person}", "to": "{person}", "people": "{person}"}

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_GUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_LONGID = re.compile(r"\b[A-Za-z0-9!_\-]{24,}\b")
_URL = re.compile(r"https?://\S+")
_PATH = re.compile(r"(?:[A-Za-z]:\\|/(?:home|Users|tmp|var|mnt|c)/)\S*")
_QUOTED = re.compile(r"[\"“”'‘’][^\"“”'‘’]{2,80}[\"“”'‘’]")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b"
                   r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\b", re.I)
_NUM = re.compile(r"\b(?:#|pr\s*|issue\s*)?\d{1,6}\b", re.I)
_IDTOKEN = re.compile(r"\b[A-Z]{2,8}(?:-[A-Z0-9]{1,10}){1,4}\b")


def scrub_text(text: str) -> str:
    t = text or ""
    for rx, rep in ((_EMAIL, "{email}"), (_URL, "{url}"), (_PATH, "{path}"), (_GUID, "{id}"), (_LONGID, "{id}")):
        t = rx.sub(rep, t)
    return t


def intent_template(q: str, slots: dict[str, str]) -> str:
    """'Who did Alex message about the CR-302 budget on 3 Dec?' -> 'who did {person} message about the {id} budget on {date}'."""
    t = scrub_text(q)
    t = _QUOTED.sub("{subject}", t)
    for value, slot in sorted(slots.items(), key=lambda kv: -len(kv[0])):
        if value and len(value) > 1:
            t = re.sub(re.escape(value), slot, t, flags=re.I)
    t = _IDTOKEN.sub("{id}", t)
    t = _DATE.sub("{date}", t)
    t = _NUM.sub("{n}", t)
    t = re.sub(r"[^\w{}\s-]", " ", t.lower())
    return re.sub(r"\s+", " ", t).strip()


def intent_key(template: str) -> str:
    return hashlib.sha256(template.encode()).hexdigest()[:24]


def split_args(args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """(constants kept verbatim, slots by name). Unknown keys are dropped (allow-list)."""
    const = {k: v for k, v in (args or {}).items() if k in CONST_ARGS and isinstance(v, (int, float, str, bool, list))
             and not (isinstance(v, str) and (_EMAIL.search(v) or _GUID.search(v) or len(v) > 40))}
    slots = {k: SLOT_ARGS[k] for k in (args or {}) if k in SLOT_ARGS}
    return const, slots


def slot_values(args: dict[str, Any]) -> dict[str, str]:
    """Values in this run's args that must never be stored, mapped to their slot names (for templating q)."""
    out: dict[str, str] = {}
    for k, v in (args or {}).items():
        if k in SLOT_ARGS and isinstance(v, str):
            out[v] = SLOT_ARGS[k]
        elif k in SLOT_ARGS and isinstance(v, list):
            for x in v:
                if isinstance(x, str):
                    out[x] = SLOT_ARGS[k]
    return out


def ref_hash(kind: str, ref: Any) -> dict[str, str]:
    return {"type": kind, "ref_hash": hashlib.sha256(str(ref).encode()).hexdigest()[:12]}
