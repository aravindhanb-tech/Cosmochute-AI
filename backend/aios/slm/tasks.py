"""Deterministic routing baseline (what the planner would do without the model) and restricted-document
synthesis inside the boundary. The OS-loop decision itself lives in cosmo.py."""

from __future__ import annotations

import re
from typing import Any

from backend.aios.slm import runtime


def deterministic_route(text: str, scope: str = "all") -> dict[str, Any]:
    """The planner's own decision, in the Cosmo Model decision shape (used for training targets and evals)."""
    from backend.aios import agent, conversation

    if conversation.classify(conversation.strip_greeting(text)) is not None:
        return {"mode": "chat", "calls": [], "confidence": 1.0}
    steps, actions = agent.plan(text, scope)
    if actions:
        return {"mode": "live", "calls": [], "actions": [a[0] for a in actions], "confidence": 0.9}
    if steps:
        return {"mode": "chain" if len(steps) > 1 else "live", "calls": [{"tool": s.tool, "args": s.args} for s in steps],
                "confidence": 0.9}
    if scope in ("teams", "github", "gitlab", "waypoint"):
        return {"mode": "clarify", "calls": [], "confidence": 0.5}
    return {"mode": "rag", "calls": [{"tool": "index.answer", "args": {"question": text}}], "confidence": 0.5}


_RESTRICTED_SYSTEM = ("Answer the question using only the numbered passages. Cite every sentence with [n]. If the passages "
                      "do not answer it, reply exactly: NOT IN SOURCES.")


def answer_restricted(question: str, passages: list[tuple[int, str]]) -> str | None:
    """Cosmo Model synthesis over restricted passages; None unless every citation is one of the given passages."""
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
