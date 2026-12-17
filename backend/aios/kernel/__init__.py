"""LangGraph multi-agent kernel: a supervisor over domain sub-graphs, a shared checkpointed state, and human review
(interrupt) for every external change."""

from __future__ import annotations

import os


def enabled() -> bool:
    if (os.environ.get("COSMO_KERNEL") or "on").strip().lower() in ("0", "off", "false", "no"):
        return False
    try:
        import langgraph  # noqa: F401
    except ImportError:
        return False
    return True


def approve(actor_id: str, approval_id: str, idem_key: str, diff_hash: str) -> dict:
    """Approve & Commit: resumes the review thread paused at interrupt(); without one, the same two-step check runs."""
    from backend.aios import gate

    if enabled():
        from backend.aios.kernel import review

        out = review.resume(actor_id, approval_id, "approve", idem_key, diff_hash)
        if out is not None:
            return out
    return gate.approve_and_commit(actor_id, approval_id, idem_key, diff_hash)


def reject(actor_id: str, approval_id: str) -> dict:
    from backend.aios import gate

    if enabled():
        from backend.aios.kernel import review

        out = review.resume(actor_id, approval_id, "reject")
        if out is not None:
            return out
    return gate.reject(actor_id, approval_id)
