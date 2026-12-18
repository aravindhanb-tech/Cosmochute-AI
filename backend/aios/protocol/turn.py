"""POST /api/turn: one conversational turn as a typed TurnResponse (see protocol/ui_blocks.py).

The turn runs through exactly the same path as /api/chat (identity, routing, kernel, permission checks, approvals);
this module only shapes the result and announces progress on the person's live stream.
"""

from __future__ import annotations

import uuid
from typing import Any, Callable

from backend.aios.protocol import events, ui_blocks as U


def _thread(body: dict[str, Any]) -> str:
    return str(body.get("thread_id") or body.get("session_id") or "") or f"thread-{uuid.uuid4().hex[:16]}"


def _active_source(user: str, thread_id: str) -> str:
    try:
        from backend.aios import identity, session_state

        principal = identity.resolve_principal(user)
        return str(session_state.load(session_state.key_for(principal, {"session_id": thread_id})).get("active_source") or "")
    except Exception:
        return ""


def build(res: dict[str, Any], *, turn_id: str, thread_id: str, trace_id: str = "", active_source: str = "") -> U.TurnResponse:
    """A TurnResponse from a chat response that envelope.respond already synthesized."""
    pending = (res.get("envelope") or {}).get("pending_approval")
    return U.TurnResponse.model_validate({
        "turn_id": turn_id, "thread_id": thread_id, "trace_id": trace_id, "active_source": active_source,
        "answer_markdown": str(res.get("answer") or ""), "tool_run": res.get("tool_run") or {"calls": []},
        "ui_blocks": res.get("ui_blocks") or [], "sources": res.get("document_sources") or [],
        "pending_approval": {k: pending[k] for k in ("approval_id", "tool", "title", "steps") if k in pending} if pending else None,
    })


def handle(body: dict[str, Any], chat: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
    """Run one turn with `chat` (the /api/chat handler) and return the TurnResponse as JSON."""
    from backend.aios import observability as obs

    user = str(body["user"])
    turn_id, thread_id = f"turn-{uuid.uuid4().hex[:16]}", _thread(body)
    msg = str(body.get("message") or body.get("text") or "")
    events.publish(user, U.TurnProgress(turn_id=turn_id, thread_id=thread_id, stage="started"))
    try:
        with obs.span("api.turn", obs.CHAIN):
            trace_id = obs.current_ids().get("trace_id", "")
            res = chat({**{k: v for k, v in body.items() if k not in ("thread_id", "text")}, "message": msg, "session_id": thread_id})
    except Exception:
        events.publish(user, U.TurnProgress(turn_id=turn_id, thread_id=thread_id, stage="failed"))
        raise
    out = build(res, turn_id=turn_id, thread_id=thread_id, trace_id=trace_id or turn_id, active_source=_active_source(user, thread_id))
    events.publish(user, U.TurnProgress(turn_id=turn_id, thread_id=thread_id, stage="done",
                                        detail=f"{len(out.tool_run.calls)} tool call(s)"))
    return out.model_dump(mode="json")
