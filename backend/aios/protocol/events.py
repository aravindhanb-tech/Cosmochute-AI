"""Live events for GET /api/stream (Server-Sent Events): workflow_alert | approval_pending | approval_committed | turn_progress.

Per person: an event published for one signed-in person is delivered only to that person's open streams. Every event is
validated against the StreamEvent contract (backend/aios/protocol/ui_blocks.py) before it is queued. A short per-person
history lets a client that reconnects with `Last-Event-ID` catch up on what it missed.
In-process (local, zero-Docker); a multi-instance deployment swaps `_deliver` for a shared broker.
"""

from __future__ import annotations

import itertools
import json
import os
import queue
import threading
import time
from collections import deque
from typing import Any, Iterator

from pydantic import TypeAdapter

from backend.aios.protocol import ui_blocks as U

_EVENT = TypeAdapter(U.StreamEvent)
_LOCK = threading.Lock()
_SUBS: dict[str, list[queue.Queue]] = {}
_HISTORY: dict[str, deque] = {}
_SEQ = itertools.count(1)
HISTORY = 50
HEARTBEAT_S = 15.0


def publish(actor_id: str, event: dict[str, Any] | Any) -> dict[str, Any]:
    """Validate and deliver one event to this person's streams. Returns the event as sent (with its id)."""
    raw = event.model_dump(mode="json") if hasattr(event, "model_dump") else dict(event)
    ev = _EVENT.validate_python(raw).model_dump(mode="json")
    item = {"seq": next(_SEQ), "event": ev}
    with _LOCK:
        _HISTORY.setdefault(actor_id, deque(maxlen=HISTORY)).append(item)
        subs = list(_SUBS.get(actor_id, []))
    for q in subs:
        try:
            q.put_nowait(item)
        except queue.Full:
            pass                                   # a stalled client: it catches up from history on reconnect
    return ev


def subscribe(actor_id: str, last_event_id: str | int | None = None) -> queue.Queue:
    q: queue.Queue = queue.Queue(maxsize=500)
    with _LOCK:
        _SUBS.setdefault(actor_id, []).append(q)
        try:
            since = int(last_event_id or 0)
        except (TypeError, ValueError):
            since = 0
        if since:
            for item in _HISTORY.get(actor_id, []):
                if item["seq"] > since:
                    q.put_nowait(item)
    return q


def unsubscribe(actor_id: str, q: queue.Queue) -> None:
    with _LOCK:
        if q in _SUBS.get(actor_id, []):
            _SUBS[actor_id].remove(q)


def frame(item: dict[str, Any]) -> bytes:
    ev = item["event"]
    return f"id: {item['seq']}\nevent: {ev['event']}\ndata: {json.dumps(ev, separators=(',', ':'))}\n\n".encode("utf-8")


def _alerts(actor_id: str, seen: set[str], announce: bool) -> None:
    """New items in the person's live notification feed become workflow_alert events (the first look only marks
    what is already there as seen, so connecting never floods the client)."""
    from backend.aios import notifications

    try:
        items = notifications.live_feed(actor_id).get("items") or []
    except Exception:
        return
    for it in items:
        nid = str(it.get("id") or "")
        if not nid or nid in seen:
            continue
        seen.add(nid)
        if announce:
            publish(actor_id, U.WorkflowAlert(id=nid, app=str(it.get("source") or ""), title=str(it.get("title") or "")[:200],
                                              detail=str(it.get("detail") or "")[:400], url=str(it.get("url") or ""),
                                              urgent=bool(it.get("urgent")), at=str(it.get("at") or "")))


def stream(actor_id: str, last_event_id: str | None = None, stop: threading.Event | None = None,
           alerts: bool = True) -> Iterator[bytes]:
    """The SSE byte stream for one connection: retry hint, catch-up, live events, heartbeats, notification alerts."""
    q = subscribe(actor_id, last_event_id)
    every = float(os.environ.get("COSMO_STREAM_ALERT_SECONDS", "60") or 60)
    seen: set[str] = set()
    next_poll = time.monotonic() if alerts and every > 0 else float("inf")
    first = True
    try:
        yield b"retry: 3000\n\n"
        while not (stop and stop.is_set()):
            if time.monotonic() >= next_poll:
                _alerts(actor_id, seen, announce=not first)
                first, next_poll = False, time.monotonic() + every
            try:
                item = q.get(timeout=min(HEARTBEAT_S, max(0.05, next_poll - time.monotonic())))
            except queue.Empty:
                yield b": keep-alive\n\n"
                continue
            yield frame(item)
    finally:
        unsubscribe(actor_id, q)
