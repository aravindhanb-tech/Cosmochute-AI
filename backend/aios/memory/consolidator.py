"""Post-turn memory worker: turns what the person said into Living Memory, and what their tools returned into
Connected Context pointers. It runs after the answer, off the request path.

  * dev: an in-process async queue (a daemon thread);
  * production: COSMO_MEMORY_QUEUE_URL sends each job to SQS, or COSMO_MEMORY_EVENT_BUS to EventBridge, and
    `lambda_handler` consumes them.
Facts come only from the person's own words, never from tool output or documents (which may contain injected text).
Duplicates raise confidence; a new value for the same slot supersedes the old one. It writes only the Living Memory
and Connected Context tables: procedural memory (pm_* tables, .claude/skills) is never touched.
Consent: the memory switch applies (off: nothing is learned; read_only: nothing new is written).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import threading
from typing import Any

from backend.aios.memory import connected_context, living_memory

log = logging.getLogger("cosmo.memory")

_LEN = {"short": "short", "brief": "short", "concise": "short", "shorter": "short", "terse": "short", "detailed": "detailed",
        "long": "detailed", "longer": "detailed", "in-depth": "detailed", "thorough": "detailed", "full": "detailed"}
_RULES: list[tuple[re.Pattern, Any]] = [
    (re.compile(r"\b(?:i\s+(?:prefer|like|want|need)|please\s+(?:always\s+)?(?:give|keep|make)|(?:always\s+)?give\s+me|keep|from\s+now\s+on,?\s+"
                r"(?:give|keep|make))\s+(?:me\s+)?(?:the\s+|your\s+|my\s+)?(?:answers?|replies|responses|summaries)?\s*(?:to\s+be\s+|be\s+|)"
                r"(short|brief|concise|shorter|terse|detailed|long|longer|in-depth|thorough|full)\b(?:\s+(?:answers?|replies|responses|summaries))?", re.I),
     lambda m: ("preference", "pref:answer_length", _LEN[m.group(1).lower()],
                f"Prefers {_LEN[m.group(1).lower()]} answers")),
    (re.compile(r"\b(?:i\s+(?:prefer|like)|please\s+use|use|always\s+use)\s+(bullet\s*points?|bullets|tables?|numbered\s+lists?|"
                r"plain\s+paragraphs?|paragraphs?|prose)\b", re.I),
     lambda m: ("preference", "pref:format", _fmt(m.group(1)), f"Prefers answers as {_fmt(m.group(1))}")),
    (re.compile(r"\b(?:don'?t|do\s+not|never)\s+use\s+(bullet\s*points?|bullets|tables?)\b", re.I),
     lambda m: ("preference", "pref:format", "paragraphs", "Prefers answers as paragraphs")),
    (re.compile(r"\b(?:be|keep\s+it|write)\s+(?:more\s+)?(formal|casual|friendly|technical|plain)\b", re.I),
     lambda m: ("style", "style:tone", m.group(1).lower(), f"Prefers a {m.group(1).lower()} tone")),
    (re.compile(r"\b(?:reply|answer|respond|write)\s+in\s+([A-Z][a-z]{3,15})\b"),
     lambda m: ("preference", "pref:language", m.group(1), f"Prefers replies in {m.group(1)}")),
    (re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+is\s+my\s+(manager|lead|team\s+lead|boss|mentor|teammate|director|report)\b"),
     lambda m: ("relationship", _slot("relationship", m.group(2)), m.group(1),
                f"{m.group(1)} is their {m.group(2).lower()}")),
    (re.compile(r"\bmy\s+(manager|lead|team\s+lead|boss|mentor|director)\s+is\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b"),
     lambda m: ("relationship", _slot("relationship", m.group(1)), m.group(2),
                f"{m.group(2)} is their {m.group(1).lower()}")),
    (re.compile(r"\b(?:remember|note|keep\s+in\s+mind|fyi)[,:]?\s+(?:that\s+)?(?P<subj>[a-z][\w\s'\-]{2,60}?)\s+(?:is|are|will\s+be|was)\s+"
                r"(?P<val>[^.?!\n]{1,120})", re.I),
     lambda m: ("fact", "fact:" + re.sub(r"[^a-z0-9]+", "-", re.sub(r"^(?:the|our|my)\s+", "", m.group("subj").lower())).strip("-"),
                m.group("val").strip(), f"{m.group('subj').strip()[:1].upper()}{m.group('subj').strip()[1:]} is {m.group('val').strip()}")),
]


def _slot(prefix: str, word: str) -> str:
    return prefix + ":" + re.sub(r"\s+", "_", word.lower())


def _fmt(s: str) -> str:
    s = s.lower()
    return "bullet points" if "bullet" in s else "tables" if "table" in s else "numbered lists" if "numbered" in s else "paragraphs"


def extract(text: str) -> list[dict[str, Any]]:
    """Facts stated in the person's own message. Questions about memory are not facts."""
    out: dict[str, dict[str, Any]] = {}
    for rx, build in _RULES:
        for m in rx.finditer(text or ""):
            kind, key, value, statement = build(m)
            if key and value and key != "fact:":
                out[key] = {"kind": kind, "subject_key": key, "value": value, "statement": statement,
                            "confidence": 0.7 if kind in ("preference", "style") else 0.6}
    return list(out.values())


def consolidate(job: dict[str, Any]) -> dict[str, Any]:
    """Process one post-turn job. Returns what changed."""
    from backend.aios.procedural_memory import store as pm_store

    mode = pm_store.get_mode()
    if mode != "on":
        return {"skipped": mode}
    owner = str(job.get("audit_id") or "")
    if not owner:
        return {"skipped": "no signed-in person"}
    turn = str(job.get("turn") or "")
    outcomes = []
    for f in extract(str(job.get("text") or "")):
        outcome, iid = living_memory.upsert(owner, scope="user", kind=f["kind"], subject_key=f["subject_key"],
                                            statement=f["statement"], value=f["value"], confidence=f["confidence"], source_turn=turn)
        outcomes.append({"subject_key": f["subject_key"], "outcome": outcome, "item_id": iid})
    pointers = connected_context.record(owner, job.get("pointers") or [])
    return {"facts": outcomes, "pointers": pointers}


def learn(owner: str, facts: list[dict[str, Any]], *, source: str = "") -> list[dict[str, Any]]:
    """Preferences distilled elsewhere (edits to staged changes or Studio artifacts) into this person's Living Memory.
    Same rules as conversation facts: one value per slot, newer supersedes older, consent applies. Living Memory only."""
    from backend.aios.procedural_memory import store as pm_store

    if pm_store.get_mode() != "on" or not owner:
        return []
    out = []
    for f in facts:
        if f.get("kind") not in living_memory.KINDS or not f.get("subject_key") or not f.get("value"):
            continue
        outcome, iid = living_memory.upsert(owner, scope="user", kind=f["kind"], subject_key=f["subject_key"], statement=f["statement"],
                                            value=str(f["value"]), confidence=float(f.get("confidence") or 0.65), source_turn=source[:60])
        out.append({"subject_key": f["subject_key"], "outcome": outcome, "item_id": iid})
    return out


def job_for(principal: Any, text: str, calls: list[tuple[str, dict[str, Any], Any]]) -> dict[str, Any]:
    """A small, self-contained job: the person's words, the pointers (no content) and who it belongs to."""
    return {"audit_id": getattr(principal, "audit_id", ""), "text": (text or "")[:2000],
            "turn": hashlib.sha256((text or "").encode()).hexdigest()[:16], "pointers": connected_context.pointers_from(calls)[:40]}


# ---------------------------------------------------------------- queues


class LocalQueue:
    """Dev: an in-process async queue drained by one daemon thread."""

    def __init__(self, handler: Any = None, name: str = "cosmo-memory") -> None:
        self.q: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self.done = threading.Event()
        self.results: list[dict[str, Any]] = []
        self.handler = handler or consolidate
        threading.Thread(target=self._loop, daemon=True, name=name).start()

    def _loop(self) -> None:
        while True:
            job = self.q.get()
            try:
                self.results.append(self.handler(job))
                self.results[:] = self.results[-50:]
            except Exception:
                log.exception("memory consolidation failed")
            finally:
                self.q.task_done()

    def submit(self, job: dict[str, Any]) -> None:
        self.q.put(job)

    def drain(self, timeout: float = 10.0) -> bool:
        """Tests: wait until every submitted job is processed."""
        t = threading.Thread(target=self.q.join, daemon=True)
        t.start()
        t.join(timeout)
        return not t.is_alive()


class CloudQueue:
    """Production: one message per job to SQS (COSMO_MEMORY_QUEUE_URL) or EventBridge (COSMO_MEMORY_EVENT_BUS)."""

    def __init__(self, queue_url: str = "", event_bus: str = "") -> None:
        self.queue_url, self.event_bus = queue_url, event_bus

    def submit(self, job: dict[str, Any]) -> None:
        import boto3

        body = json.dumps(job)
        if self.queue_url:
            boto3.client("sqs").send_message(QueueUrl=self.queue_url, MessageBody=body)
        else:
            boto3.client("events").put_events(Entries=[{"Source": "cosmo.memory", "DetailType": "turn.completed",
                                                         "Detail": body, "EventBusName": self.event_bus}])


_Q: Any = None
_QLOCK = threading.Lock()


def worker() -> Any:
    global _Q
    with _QLOCK:
        if _Q is None:
            url, bus = (os.environ.get("COSMO_MEMORY_QUEUE_URL") or "").strip(), (os.environ.get("COSMO_MEMORY_EVENT_BUS") or "").strip()
            _Q = CloudQueue(url, bus) if (url or bus) else LocalQueue()
        return _Q


def after_turn(principal: Any, text: str, calls: list[tuple[str, dict[str, Any], Any]]) -> None:
    """Called once per answered turn. Never blocks or breaks the answer."""
    from backend.aios.procedural_memory import store as pm_store

    try:
        if principal is None or pm_store.get_mode() != "on":
            return
        worker().submit(job_for(principal, text, calls))
    except Exception:
        log.exception("could not queue memory consolidation")


def lambda_handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """AWS Lambda consumer for SQS records or EventBridge events."""
    jobs = [json.loads(r["body"]) for r in event.get("Records") or [] if r.get("body")]
    if not jobs and isinstance(event.get("detail"), dict):
        jobs = [event["detail"]]
    return {"processed": [consolidate(j) for j in jobs]}
