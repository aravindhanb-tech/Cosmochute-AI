"""Supervisor: decides, every turn, which domain sub-graph answers.

  * continue: a short follow-up that names nothing new ("briefly", "summarize", "in short?") stays on the app the
    conversation is on and re-reads `last_tool_payload` there. It never falls back to SharePoint or document search.
  * switch: the person names another app or a document ("what about in WayPoint?", "the COS pdf in SharePoint"):
    that domain's sub-graph takes the turn at once.
  * fresh: anything else goes to the domain the question points at, and the turn's planner picks the tools.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from typing import Any

from langgraph.graph import END, START, StateGraph

from backend.aios.kernel import checkpointer, runtime
from backend.aios.kernel.state import SharedGraphState
from backend.aios.kernel.subgraphs import FAMILY_DOMAIN, MODULES

_NAMED = {
    "waypoint": r"\bway\s*point\b",
    "github": r"\bgit\s*hub\b|\bpull\s+requests?\b|\bPRs?\s*#?\d+",
    "gitlab": r"\bgit\s*lab\b|\bmerge\s+requests?\b|\bMRs?\s*!?\d+",
    "teams": r"\b(?:ms\s+)?teams\b|\bchats?\b|@\s*mention",
    "calendar": r"\b(?:calendar|outlook|meetings?|free\s*/?\s*busy|availability)\b",
    "documents": r"\b(?:share\s*point|one\s*drive|pdfs?|docx?|word\s+docs?|documents?|files?|specs?|icds?|con\s*ops)\b|\.(?:pdf|docx?|xlsx)\b",
    "studio": r"@\s*studio\b",
}
_NAMED_RX = {k: re.compile(v, re.I) for k, v in _NAMED.items()}


def named_sources(q: str) -> list[str]:
    """Apps or documents the person names in this message, in the order they appear."""
    from backend.aios import doc_files

    hits = sorted((m.start(), k) for k, rx in _NAMED_RX.items() for m in [rx.search(q or "")] if m)
    out = list(dict.fromkeys(k for _, k in hits))
    if "documents" not in out and doc_files.filename_in(q or ""):
        out.append("documents")
    return out


def _topic(q: str) -> str:
    from backend.aios import sharepoint_ask

    words, acronyms = sharepoint_ask.terms(q)
    return " ".join((acronyms + words)[:4])


_FAMILY_TOOLS = {"documents": ("sharepoint.", "index.", "documents."), "github": ("github.",), "gitlab": ("gitlab.",),
                 "waypoint": ("waypoint.",), "teams": ("teams.",), "calendar": ("calendar.",)}
_SPLIT = re.compile(r"\s*(?:[,;:]|\band\b|\balso\b|\bplus\b|\bwith\b|\bagainst\b|\bversus\b|\bvs\.?)\s*", re.I)


def clause_for(q: str, source: str) -> str:
    """The part of a multi-app question that names this app ("…, open GitHub issues, and …" -> "open GitHub issues")."""
    rx = _NAMED_RX.get(source)
    parts = [x for x in _SPLIT.split(q or "") if x and x.strip()]
    hit = [x for x in parts if rx and rx.search(x)]
    return hit[0].strip() if hit else q


def _own(source: str, clause: str, scope: str, chat: dict[str, Any]) -> list[dict[str, Any]]:
    from backend.aios import agent

    fam = _FAMILY_TOOLS[source]
    if source == "documents":
        return []                                   # a document question keeps the whole sentence (the comparison is the point)
    steps = (agent.github_steps(clause, scope, chat) if source == "github" else []) or agent.plan(clause, scope)[0]
    return [x for x in _steps_out(steps) if x["tool"].startswith(fam)]


_DEFAULT = {
    "documents": lambda q, c: [{"tool": "sharepoint.ask", "args": {"question": q}, "why": "the document"}],
    "github": lambda q, c: [{"tool": "github.list_issues", "args": {"state": "open"}, "why": "open GitHub issues"}],
    "gitlab": lambda q, c: [{"tool": "gitlab.list_issues", "args": {}, "why": "open GitLab issues"}],
    "waypoint": lambda q, c: [{"tool": "waypoint.search", "args": {"query": _topic(c)} if _topic(c) else {},
                               "why": "WayPoint requirements on this topic"}],
    "teams": lambda q, c: [{"tool": "teams.messages", "args": {"days": 7}, "why": "recent Teams messages"}],
    "calendar": lambda q, c: [{"tool": "calendar.meetings", "args": {"when": "both"}, "why": "your meetings"}],
}


def _cross_for(source: str):
    def run(q: str, scope: str, chat: dict[str, Any]) -> list[dict[str, Any]]:
        c = clause_for(q, source)
        return _own(source, c, scope, chat) or _DEFAULT[source](q, c)
    return run


# what each source contributes to a question that spans several of them (reads only): its own part of the question,
# planned by that app's own planner
_CROSS = {k: _cross_for(k) for k in _DEFAULT}


def _steps_out(steps: list[Any]) -> list[dict[str, Any]]:
    return [{"tool": s.tool, "args": dict(s.args), "why": getattr(s, "why", "")} for s in steps or []]


def classify(q: str, scope: str, chat: dict[str, Any], graph_state: SharedGraphState) -> dict[str, Any]:
    """The routing decision for one turn: kind, domain, fixed steps (if any) and a one-line reason."""
    from backend.aios import agent, session_state

    active = chat.get("active_source") or graph_state.get("active_source") or ""
    from backend.aios.kernel.subgraphs import studio_builder

    if studio_builder.wants_studio(q, graph_state.get("studio_artifact_id") or ""):
        return {"turn_kind": "fresh", "domain": "studio_builder", "planned": [], "reason": "studio"}
    if not chat.get("last") and graph_state.get("last_tool_payload"):
        chat = {**chat, "last": graph_state["last_tool_payload"]}       # the checkpoint remembers what the session forgot
    named = named_sources(q)
    # the daily brief and the approval queue: today's calendar + Cosmo's own approvals, never a document search
    brief = agent.brief_steps(q, scope) if "documents" not in named else []
    if brief:
        return {"turn_kind": "cross", "domain": "m365_teams", "planned": _steps_out(brief), "reason": "daily brief and approvals"}
    # "what about the meeting, explain": the meeting the last answer returned, read in full by its event id
    ref = agent.meeting_ref_steps(q, chat, graph_state.get("active_entities") or [])
    if ref:
        return {"turn_kind": "continue", "domain": "m365_teams", "planned": _steps_out(ref),
                "reason": "follow-up about the meeting in the last answer"}
    cross = [n for n in named if n in _CROSS]
    # several apps of one agent ("my teams meetings": Teams + Calendar) stay one question for that agent
    if len({FAMILY_DOMAIN.get(n, n) for n in cross}) >= 2 and not session_state.is_condense(q):
        # one question across several sources: one Code Mode script reads them all in this turn
        steps = [st for n in cross for st in _CROSS[n](q, scope, chat)]
        return {"turn_kind": "cross", "domain": FAMILY_DOMAIN.get(cross[0], "sharepoint_rag"), "planned": steps,
                "reason": "across " + " and ".join(cross)}
    held = session_state.focus(chat) or []
    # the app named is the one the item in view came from, so naming it is not a new target ("explain that MR in GitLab")
    if (named and held and not agent.time_args(q) and session_state.refers_back(q, chat) and session_state._FOLLOW.search(q)
            and set(named) <= {e.get("src", "") for e in held}):
        steps = session_state.followup_steps(q, chat, agent.Step)
        if steps and agent.planner_overrides(q, steps):
            steps = []                     # the question asks something else about it ("did I attend?"): plan it fresh
        if steps:
            from backend.aios.kernel.subgraphs import domain_of_tool

            return {"turn_kind": "continue", "domain": domain_of_tool(steps[0].tool) or FAMILY_DOMAIN.get(named[0], "sharepoint_rag"),
                    "planned": _steps_out(steps), "reason": f"follow-up about the {named[0]} item in the last answer"}
    # an action (send, share, upload, book): the agent that owns what the planner understood ("send a message to janhavi saying the test
    # report is ready" is a Teams action, not a document search, whatever words it shares with documents)
    try:
        from backend.aios.kernel.subgraphs import domain_of_tool

        from backend.aios import act_plan

        fresh = [x for x in agent.plan(q, scope)[0] if x.tool in set(act_plan.ACTION_TOOL.values())]
    except Exception:
        fresh = []
    doms = [d for d in (domain_of_tool(x.tool) for x in fresh) if d]
    if doms:
        return {"turn_kind": "fresh", "domain": doms[0], "planned": _steps_out([x for x in fresh if domain_of_tool(x.tool) == doms[0]]),
                "reason": "new question: an action, for the agent that can do it"}
    if named and not session_state.is_condense(q):
        target = named[0]
        switching = bool(active) and FAMILY_DOMAIN.get(target) != FAMILY_DOMAIN.get(active)
        # only a mid-conversation switch is fixed here; a first question is planned by the model inside the sub-graph
        steps = ((agent.github_steps(q, scope, chat) if target == "github" else []) or agent.switch_steps(q, chat, scope)) if switching else []
        return {"turn_kind": "switch" if switching else "fresh", "domain": FAMILY_DOMAIN.get(target, "sharepoint_rag"),
                "planned": _steps_out(steps), "reason": f"named {target}"}
    if session_state.is_condense(q) and active and (chat.get("last") or session_state.doc_lock(chat) or session_state.focus(chat)):
        steps = agent.context_steps(q, chat, scope)
        if steps:
            return {"turn_kind": "continue", "domain": FAMILY_DOMAIN.get(active, "sharepoint_rag"), "planned": _steps_out(steps),
                    "reason": f"short follow-up: stays on {active}"}
    if scope in ("teams",):
        dom = "m365_teams"
    elif scope in ("github", "gitlab"):
        dom = "git_engineering"
    elif scope == "waypoint":
        dom = "waypoint_ops"
    elif scope in ("documents", "sharepoint", "m365"):
        dom = "sharepoint_rag"
    else:
        dom = FAMILY_DOMAIN.get(active, "sharepoint_rag")
    return {"turn_kind": "fresh", "domain": dom, "planned": [], "reason": "new question"}


def _supervise(s: SharedGraphState) -> dict[str, Any]:
    turn = runtime.current()
    d = classify(s.get("question", ""), s.get("scope", "all"), turn["chat_state"], s)
    return {**d, "response": {}}


def _route(s: SharedGraphState) -> str:
    return s.get("domain") if s.get("domain") in MODULES else "sharepoint_rag"


def _finish(s: SharedGraphState) -> dict[str, Any]:
    """Carry this turn's outcome into the shared state the next turn starts from."""
    from backend.aios import session_state
    from backend.aios.kernel.subgraphs import domain_of_tool

    turn = runtime.current()
    chat = turn["chat_state"]
    res = s.get("response") or {}
    tools = [x.get("tool", "") for x in (res.get("agent_trace") or {}).get("steps") or []]
    used = next((domain_of_tool(t) for t in tools if domain_of_tool(t)), "")
    docs = [{"cite": c.get("cite", ""), "title": c.get("title", ""), "url": c.get("url") or c.get("web_url") or ""}
            for c in res.get("source_cards") or []]
    pending = turn.get("pending") or {}
    focus = session_state.focus(chat) or []
    focus = focus if isinstance(focus, list) else [focus]
    ents = [{k: e[k] for k in ("kind", "ref", "event_id", "chat_id", "provider", "src", "title", "start", "organizer") if e.get(k)}
            for e in focus if e.get("ref") or e.get("event_id")][:10]
    # organizer emails come from this turn's own results (session state keeps references only, never addresses)
    org_mail = {str(m.get("event_id")): str((m.get("organizer") or {}).get("email") or "")
                for _t, _a, r in (turn.get("calls") or []) if isinstance(r, dict)
                for m in (r.get("meetings") or ([r["meeting"]] if r.get("meeting") else [])) if m.get("event_id")}
    for e in ents:
        if org_mail.get(str(e.get("event_id") or "")):
            e["organizer_email"] = org_mail[str(e["event_id"])]
    ids = [f"{e.get('kind', 'item')}:{e.get('event_id') or e.get('ref')}" for e in ents]
    refs = dict(s.get("active_refs") or {}) if not (ents or tools) else {}
    for e in reversed(ents):                         # the first (newest) item of each kind wins
        key, val = _REF_KEY.get((e.get("kind"), e.get("provider", "")), _REF_KEY.get((e.get("kind"), ""), ("", "")))
        if key:
            refs[key] = str(e.get(val) or e.get("ref") or "")
    if (pending or {}).get("approval_id"):
        refs["approval_id"] = str(pending["approval_id"])
    out: dict[str, Any] = {"active_source": chat.get("active_source") or s.get("active_source") or "",
                           "active_refs": {k: v for k, v in refs.items() if v},
                           "last_tool_payload": [{"tool": x["tool"], "args": x["args"]} for x in chat.get("last") or []]
                           or s.get("last_tool_payload") or [],
                           # a turn that read something replaces them; a turn that read nothing keeps them
                           "active_entity_ids": ids if (ents or tools) else (s.get("active_entity_ids") or []),
                           "active_entities": ents if (ents or tools) else (s.get("active_entities") or []),
                           "retrieved_documents": docs,          # only documents this turn actually read and cited
                           "pending_action": pending or s.get("pending_action") or {},
                           "planned": []}
    if used and s.get("domain") != "studio_builder":      # Studio reads other apps but stays the agent that answered
        out["domain"] = used
    return out


# which typed reference each kind of item fills in SharedGraphState.active_refs: (kind, provider) -> (name, entity field)
_REF_KEY = {("meeting", ""): ("event_id", "event_id"), ("thread", ""): ("chat_id", "chat_id"), ("group", ""): ("chat_id", "ref"),
            ("mr", ""): ("mr_iid", "ref"), ("issue", "gitlab"): ("issue_iid", "ref"), ("pipeline", ""): ("pipeline_id", "ref"),
            ("document", ""): ("doc_id", "ref"), ("waypoint", ""): ("waypoint_task_id", "ref"), ("cr", ""): ("waypoint_task_id", "ref")}

_GRAPH: Any = None
_LOCK = threading.Lock()


def graph() -> Any:
    global _GRAPH
    with _LOCK:
        if _GRAPH is None:
            g = StateGraph(SharedGraphState)
            from backend.aios import observability as obs

            g.add_node("supervise", obs.traced("kernel.supervise", obs.CHAIN)(_supervise))
            for name, mod in MODULES.items():
                g.add_node(name, mod.build())
                g.add_edge(name, "finish")
            g.add_node("finish", obs.traced("kernel.finish", obs.CHAIN)(_finish))
            g.add_edge(START, "supervise")
            g.add_conditional_edges("supervise", _route, list(MODULES))
            g.add_edge("finish", END)
            _GRAPH = g.compile(checkpointer=checkpointer.get())
        return _GRAPH


def reset() -> None:
    global _GRAPH
    with _LOCK:
        _GRAPH = None


def thread_for(session_key: str) -> str:
    return "chat:" + hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:32]


def run_turn(session_key: str, principal: Any, *, q: str, scope: str, chat_state: dict[str, Any], engine: Any,
             studio_focus: str = "") -> dict[str, Any]:
    """One chat turn through the kernel. `engine(planned_steps | None)` answers with the live tools."""
    from backend.aios import observability as obs

    with obs.span("kernel.turn", obs.CHAIN, cosmo__scope=scope) as sp:
        res = _run_turn(session_key, principal, q=q, scope=scope, chat_state=chat_state, engine=engine, studio_focus=studio_focus)
        k = ((res or {}).get("agent_trace") or {}).get("kernel") or {}
        sp.set_attribute("cosmo.domain", str(k.get("domain", "")))
        sp.set_attribute("cosmo.turn_kind", str(k.get("turn", "")))
        return res


def _run_turn(session_key: str, principal: Any, *, q: str, scope: str, chat_state: dict[str, Any], engine: Any,
              studio_focus: str = "") -> dict[str, Any]:
    from backend.aios.memory import quartermaster

    # Quartermaster runs ahead of the supervisor: a small, budgeted context packet for the sub-graph this turn heads to
    try:
        packet = quartermaster.build(principal, q, classify(q, scope, chat_state, {}).get("domain", ""))
    except Exception:          # memory must never cost an answer
        logging.getLogger("cosmo.memory").exception("context packet failed")
        packet = quartermaster.ContextPacket(status="empty")
    turn = {"engine": engine, "chat_state": chat_state, "pending": None, "packet": packet, "principal": principal}
    token = runtime.bind(turn)
    try:
        cfg = {"configurable": {"thread_id": thread_for(session_key)}}
        start = {"studio_artifact_id": studio_focus} if studio_focus else {}   # the artifact open in the Studio pane
        out = graph().invoke({**start, "question": q, "scope": scope, "user_identity": {"label": getattr(principal, "label", ""),
                                                                              "audit_id": getattr(principal, "audit_id", "")}}, cfg)
    finally:
        runtime.release(token)
    res = dict(out.get("response") or {})
    if isinstance(res.get("agent_trace"), dict):
        res["agent_trace"] = {**res["agent_trace"], "kernel": {"domain": out.get("domain", ""), "turn": out.get("turn_kind", ""),
                                                                "reason": out.get("reason", "")}}
        res["agent_trace"]["context"] = packet.trace()
        try:
            from backend.aios.improvement import trajectory_exporter

            trajectory_exporter.record_turn(principal, q, res["agent_trace"]["kernel"], res)
        except Exception:
            logging.getLogger("cosmo.improvement").exception("could not record the turn")
    return res


def snapshot(session_key: str) -> SharedGraphState:
    return graph().get_state({"configurable": {"thread_id": thread_for(session_key)}}).values or {}
