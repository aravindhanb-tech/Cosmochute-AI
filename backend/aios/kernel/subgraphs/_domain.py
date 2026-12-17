"""Shared shape of a domain sub-graph: keep only this domain's steps, then act.

`act` executes the steps the supervisor fixed for this turn (a follow-up or an explicit switch) through the same live
tools, permission checks and renderers as every other path; with no fixed steps the turn's planner decides inside
this domain's turn. Any change it stages is paused for human review (see kernel/review.py).
"""

from __future__ import annotations

from typing import Any, Callable

from langgraph.graph import END, START, StateGraph

from backend.aios.kernel import runtime
from backend.aios.kernel.state import SharedGraphState


def owns(prefixes: tuple[str, ...], tool: str) -> bool:
    return any(tool == p or tool.startswith(p) for p in prefixes)


def build(name: str, prefixes: tuple[str, ...], act: Callable[[SharedGraphState], dict[str, Any]] | None = None,
          code_mode: bool = False) -> Any:
    """`code_mode`: a turn that needs several calls runs them as one sandboxed script (see backend/aios/codemode)."""

    from backend.aios import contracts as C

    @C.node(C.NodeIn, C.PlanOut)
    def plan(s: SharedGraphState) -> dict[str, Any]:
        steps = s.get("planned") or []
        keep = steps if s.get("turn_kind") == "cross" else [p for p in steps if owns(prefixes, p.get("tool", ""))]
        return {"planned": keep, "domain": name}

    @C.node(C.NodeIn, C.ActOut)
    def run(s: SharedGraphState, engine: Any = C.Depends(C.current_engine)) -> dict[str, Any]:
        steps = s.get("planned") or None
        res = engine(steps, code_mode=bool(code_mode and steps and len(steps) >= 2))
        return {"response": res}

    from backend.aios import observability as obs

    g = StateGraph(SharedGraphState)
    g.add_node("plan", obs.traced(f"agent.{name}.plan", obs.AGENT, agent__name=name)(plan))
    g.add_node("act", obs.traced(f"agent.{name}.act", obs.AGENT, agent__name=name)(act or run))
    g.add_edge(START, "plan")
    g.add_edge("plan", "act")
    g.add_edge("act", END)
    return g.compile()
