"""Quartermaster: before the supervisor runs, assembles one small context packet for the turn's sub-graph:

  1. the matching verified procedure from procedural memory (if any), for that sub-graph's tools;
  2. the person's current Living Memory facts (preferences first);
  3. Connected Context pointers this person may see, of the kinds that sub-graph works with.

The packet has a hard token budget (COSMO_CONTEXT_BUDGET_TOKENS, default 400) and time limit; lines that don't fit
are dropped, never cut mid-way past the budget. It is background for the model, never document Sources.
"""

from __future__ import annotations

import concurrent.futures as cf
import contextvars
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any

from backend.aios.memory import connected_context, living_memory

_POOL = cf.ThreadPoolExecutor(max_workers=4, thread_name_prefix="cosmo-qm")
_DOMAIN_TOOLS = {"m365_teams": ("teams.", "calendar.", "people."), "sharepoint_rag": ("sharepoint.", "index.", "documents"),
                 "git_engineering": ("github.", "gitlab.", "git."), "waypoint_ops": ("waypoint.",)}


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int((os.environ.get(name) or "").strip() or default))
    except ValueError:
        return default


def tokens(text: str) -> int:
    """Conservative estimate: about 4 characters per token, rounded up."""
    return math.ceil(len(text or "") / 4)


@dataclass
class ContextPacket:
    text: str = ""
    tokens: int = 0
    budget: int = 0
    procedure: str = ""
    facts: list[dict[str, Any]] = field(default_factory=list)
    pointers: list[dict[str, Any]] = field(default_factory=list)
    preferences: dict[str, str] = field(default_factory=dict)
    dropped: int = 0
    ms: float = 0.0
    status: str = "ok"          # ok | empty | timeout | off

    def trace(self) -> dict[str, Any]:
        return {"tokens": self.tokens, "budget": self.budget, "facts": len(self.facts), "pointers": len(self.pointers),
                "procedure": bool(self.procedure), "dropped": self.dropped, "ms": self.ms, "status": self.status}


def _procedure(q: str, domain: str) -> str:
    from backend.aios.procedural_memory import recall, scrub

    inj = recall.quartermaster(scrub.intent_template(q, {}), q)
    if not inj.block or not inj.match:
        return ""
    pre = _DOMAIN_TOOLS.get(domain)
    tools = [s.get("tool") or s.get("target", "") for s in inj.match.steps]
    if pre and tools and not any(str(t).startswith(pre) for t in tools):
        return ""                                    # a playbook for another sub-graph
    return inj.block


def build(principal: Any, q: str, domain: str = "", *, budget_tokens: int | None = None, timeout_ms: int | None = None) -> ContextPacket:
    """Never raises; returns an empty packet when memory is off, nothing applies or time runs out."""
    from backend.aios.procedural_memory import store as pm_store

    t0 = time.perf_counter()
    budget = max(0, int(budget_tokens)) if budget_tokens is not None else _env_int("COSMO_CONTEXT_BUDGET_TOKENS", 400)
    pkt = ContextPacket(budget=budget)
    if principal is None or not getattr(principal, "audit_id", ""):
        pkt.status = "empty"
        return pkt
    if pm_store.get_mode() == "off":
        pkt.status = "off"
        return pkt
    timeout = (timeout_ms if timeout_ms is not None else _env_int("COSMO_CONTEXT_TIMEOUT_MS", 300)) / 1000

    def gather() -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        kinds = connected_context.DOMAIN_KINDS.get(domain)
        return (_procedure(q, domain), living_memory.recall(principal, q, k=8),
                connected_context.resolve(principal, q, kinds=kinds, limit=8))

    try:
        # run with this request's context (its Microsoft sign-in): a bare worker thread would see no session
        proc, facts, pointers = _POOL.submit(contextvars.copy_context().run, gather).result(timeout=timeout)
    except cf.TimeoutError:
        pkt.status, pkt.ms = "timeout", round((time.perf_counter() - t0) * 1000, 1)
        return pkt
    except Exception:
        pkt.status, pkt.ms = "empty", round((time.perf_counter() - t0) * 1000, 1)
        return pkt
    # priority order: verified procedure, then what the person told us, then pointers
    blocks: list[tuple[str, str, Any]] = []
    if proc:
        blocks.append(("procedure", "Verified procedure: " + proc, proc))
    for f in facts:
        blocks.append(("fact", f"- {f['statement']}", f))
    for p in pointers:
        blocks.append(("pointer", f"- {p['kind'].replace('_', ' ')} · {p['title'] or p['ref']} ({p['source']})", p))
    heads = {"fact": "What this person has told us (current):", "pointer": "Things they recently worked with (pointers, not sources):"}
    lines: list[str] = []
    used = 0
    opened: set[str] = set()
    for kind, line, obj in blocks:
        add = ([heads[kind]] if kind in heads and kind not in opened else []) + [line]
        cost = tokens("\n".join(add)) + (1 if lines else 0)
        if used + cost > budget:
            pkt.dropped += 1
            continue
        lines += add
        used += cost
        if kind in heads:
            opened.add(kind)
        if kind == "procedure":
            pkt.procedure = obj
        elif kind == "fact":
            pkt.facts.append(obj)
        else:
            pkt.pointers.append(obj)
    pkt.text = "\n".join(lines)
    pkt.tokens = tokens(pkt.text)
    pkt.preferences = {f["subject_key"]: f["value"] for f in facts if f["kind"] in ("preference", "style")}
    pkt.status = "ok" if lines else "empty"
    pkt.ms = round((time.perf_counter() - t0) * 1000, 1)
    return pkt
