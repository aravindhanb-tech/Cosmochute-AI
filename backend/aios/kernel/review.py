"""Human review for every external change (booking a meeting, sharing a file, creating or closing an issue, posting a
review, merging): one LangGraph thread per staged change, paused at interrupt() with the diff preview.

The thread resumes only on the person's own decision. Approving still needs both steps: the diff is inspected first
(which records its hash), then Approve & Commit sends the idempotency key and that hash; the commit re-checks both and
re-reads the target, so a change made after review is refused.
"""

from __future__ import annotations

import threading
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.aios.kernel import checkpointer

_DONE = ("committed", "cancelled", "failed")


class ReviewState(TypedDict, total=False):
    approval_id: str
    tool: str
    actor_id: str
    preview: dict[str, Any]
    status: str
    result: dict[str, Any]
    error: str
    error_kind: str


def _await_human(s: ReviewState) -> dict[str, Any]:
    from backend.aios import gate

    decision = interrupt({"kind": "review_changes", "approval_id": s["approval_id"], "tool": s["tool"], "preview": s["preview"]})
    decision = decision if isinstance(decision, dict) else {}
    if decision.get("actor_id") != s["actor_id"]:
        return {"status": "approval_required", "error": "Only the person who requested this change can approve it.",
                "error_kind": "denied"}
    try:
        if decision.get("decision") == "reject":
            return {"status": "cancelled", "result": gate.reject(s["actor_id"], s["approval_id"]), "error": "", "error_kind": ""}
        if decision.get("decision") != "approve":
            return {"status": "approval_required", "error": "Approve or cancel this change.", "error_kind": "input"}
        res = gate.approve_and_commit(s["actor_id"], s["approval_id"], str(decision.get("idem_key") or ""),
                                      str(decision.get("diff_hash") or ""))
        return {"status": "committed", "result": res, "error": "", "error_kind": ""}
    except gate.GateDenied as e:
        # not reviewed yet, a different diff, expired, or the target changed: stays paused unless the gate closed it
        row = gate._row(s["approval_id"])
        closed = row["status"] in ("rejected", "expired", "failed")
        return {"status": "failed" if closed else "approval_required", "error": str(e), "error_kind": "denied"}
    except Exception as e:      # the tool itself failed while committing: the gate marked it failed
        return {"status": "failed", "error": str(e), "error_kind": type(e).__name__}


def _next(s: ReviewState) -> str:
    return END if s.get("status") in _DONE else "await_human"


_GRAPH: Any = None
_LOCK = threading.Lock()


def graph() -> Any:
    global _GRAPH
    with _LOCK:
        if _GRAPH is None:
            g = StateGraph(ReviewState)
            g.add_node("await_human", _await_human)
            g.add_edge(START, "await_human")
            g.add_conditional_edges("await_human", _next, ["await_human", END])
            _GRAPH = g.compile(checkpointer=checkpointer.get())
        return _GRAPH


def reset() -> None:
    global _GRAPH
    with _LOCK:
        _GRAPH = None


def thread_id(approval_id: str) -> str:
    return f"review:{approval_id}"


def _cfg(approval_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id(approval_id)}}


def waiting(approval_id: str) -> dict[str, Any] | None:
    """The preview this change is paused on, or None if no review thread is waiting."""
    snap = graph().get_state(_cfg(approval_id))
    for t in snap.tasks or ():
        for i in t.interrupts or ():
            return i.value
    return None


def open_review(actor_id: str, os_action: dict[str, Any] | None) -> dict[str, Any] | None:
    """Pause a staged change at interrupt(). Returns the pending action, or None when nothing needs review."""
    appr = (os_action or {}).get("approval") or {}
    aid = appr.get("approval_id")
    if not aid or (os_action or {}).get("status") != "approval_required":
        return None
    if waiting(aid) is None:
        graph().invoke({"approval_id": aid, "tool": appr.get("tool") or os_action.get("tool", ""), "actor_id": actor_id,
                        "preview": {k: appr.get(k) for k in ("title", "target", "summary", "warnings", "expires_in")},
                        "status": "approval_required"}, _cfg(aid))
    return {"approval_id": aid, "tool": appr.get("tool") or os_action.get("tool", ""), "title": appr.get("title") or "",
            "status": "approval_required", "thread_id": thread_id(aid)}


def resume(actor_id: str, approval_id: str, decision: str, idem_key: str = "", diff_hash: str = "") -> dict[str, Any] | None:
    """Resume the paused thread with the person's decision. None when no thread waits on this change."""
    from backend.aios import gate

    if waiting(approval_id) is None:
        return None
    out = graph().invoke(Command(resume={"decision": decision, "actor_id": actor_id, "idem_key": idem_key,
                                         "diff_hash": diff_hash}), _cfg(approval_id))
    if out.get("error"):
        if out.get("error_kind") in ("denied", "input"):
            raise gate.GateDenied(out["error"])
        raise ValueError(out["error"])
    return out.get("result") or {}


def status(approval_id: str) -> str:
    vals = graph().get_state(_cfg(approval_id)).values or {}
    return str(vals.get("status") or "")
