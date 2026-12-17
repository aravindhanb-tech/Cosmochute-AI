"""Studio builder: makes and edits Docs, Slides, Web previews and Dashboards from live tool data.

  * "make a dashboard of my open GitHub issues" -> reads the named app now (Code Mode when several calls), builds the
    artifact from what came back, and opens it in the Studio pane.
  * "make slides from this" -> builds from the items this conversation already read.
  * with an artifact open: "rename it to …", "remove slide 2", "add a section about X: …", "refresh" -> a new version.
Nothing is invented: with no live data to build from, it asks what to build it from. Sources stay limited to real
documents the turn read.
"""

from __future__ import annotations

import re
import time
from typing import Any

from backend.aios.kernel import runtime
from backend.aios.kernel.subgraphs import _domain

NAME = "studio_builder"
TOOLS = ("studio.",)

_KIND = [("slides", r"\b(?:slides?|slide\s*deck|deck|presentation|ppt)\b"), ("dashboard", r"\b(?:dashboard|tiles|kpis?|metrics\s+view)\b"),
         ("web", r"\b(?:web\s*page|webpage|web\s+preview|site|landing\s+page|html\s+page)\b"),
         ("docs", r"\b(?:doc|document|report|write-?up|brief|memo)\b")]
_MAKE = re.compile(r"\b(?:make|create|build|generate|draft|turn|put|prepare|produce)\b", re.I)
_EDIT = re.compile(r"\b(?:rename|retitle|title\s+it|remove|delete|drop|add\s+(?:a\s+|an\s+)?(?:new\s+)?(?:section|slide|tile|block)|"
                   r"refresh|update\s+(?:it|the\s+data)|latest\s+data)\b", re.I)
_REFRESH = re.compile(r"\b(?:refresh|update\s+(?:it|the\s+data)|latest\s+data|re-?run)\b", re.I)
_APP_NAMES = {"github": "GitHub", "gitlab": "GitLab", "waypoint": "WayPoint", "teams": "Teams", "calendar": "Calendar",
              "sharepoint": "SharePoint", "onedrive": "OneDrive", "documents": "Documents"}
_APPS = re.compile(r"\b(?:github|gitlab|waypoint|sharepoint|onedrive)\b", re.I)
_FROM_HERE = re.compile(r"\b(?:this|these|that|those|it|the\s+above|above|results?)\b", re.I)


def kind_of(q: str) -> str:
    return next((k for k, rx in _KIND if re.search(rx, q or "", re.I)), "")


def wants_studio(q: str, active_artifact: str = "") -> bool:
    """A request to build an artifact, or to edit the one that's open."""
    if re.search(r"@\s*studio\b", q or "", re.I):
        return True
    if _MAKE.search(q or "") and kind_of(q) and re.search(r"\b(?:of|from|for|about|with|on|into|as)\b", q or "", re.I):
        return True
    return bool(active_artifact and _EDIT.search(q or ""))


def _data_question(q: str) -> str:
    t = re.sub(r"@\s*studio\b", " ", q, flags=re.I)
    t = _MAKE.sub(" ", t)
    for _, rx in _KIND:
        t = re.sub(rx, " ", t, flags=re.I)
    t = re.sub(r"^\W*(?:me\s+)?(?:a|an|the)?\s*(?:of|from|for|about|with|on|into|as)\s+", " ", t.strip(), flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" .?!")


def _steps(dq: str, scope: str, chat: dict[str, Any]) -> list[dict[str, Any]]:
    from backend.aios import agent
    from backend.aios.kernel import supervisor

    steps = [{"tool": s.tool, "args": dict(s.args), "why": s.why} for s in agent.plan(dq, scope)[0]]
    if steps:
        return steps
    for n in supervisor.named_sources(dq):
        if n == "github":
            return [{"tool": s.tool, "args": dict(s.args), "why": s.why} for s in agent.github_steps(dq, scope, chat)] or \
                supervisor._CROSS["github"](dq, scope, chat)
        if n in supervisor._CROSS:
            return supervisor._CROSS[n](dq, scope, chat)
    return []


def _title(kind: str, dq: str, rows: list[dict[str, Any]]) -> str:
    base = dq[:1].upper() + dq[1:] if dq and not _FROM_HERE.fullmatch(dq) else ""
    if not base:
        srcs = sorted({_APP_NAMES.get(r["source"].lower(), r["source"].title()) for r in rows})
        base = " & ".join(srcs) + " overview" if srcs else "Overview"
    base = _APPS.sub(lambda m: _APP_NAMES[m.group(0).lower()], base)
    return base[:120]


def _reply(text: str, art: dict[str, Any] | None, *, sources: dict[str, Any] | None = None) -> dict[str, Any]:
    from backend.aios import chat

    res = chat._resp(text, "Studio", time.perf_counter(), mode="studio")
    src = sources or {}
    res.update(route="live", sources=src.get("sources") or [], source_cards=src.get("source_cards") or [])
    if art:
        res["studio_artifact"] = art
    res.setdefault("agent_trace", {})
    steps = ((src.get("agent_trace") or {}).get("steps")) or []
    if steps:                                   # the app reads Studio built on (for traces and training records)
        res["agent_trace"] = {**res["agent_trace"], "steps": steps}
    return res


def _act(s: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import studio
    from backend.aios.studio import StudioError

    turn = runtime.current()
    principal, chat = turn.get("principal"), turn["chat_state"]
    q, scope, active = s.get("question", ""), s.get("scope", "all"), s.get("studio_artifact_id") or ""
    if principal is None:
        return {"response": _reply("Sign in to use Studio.", None)}
    try:
        # 1. edits to the open artifact
        if active and not (_MAKE.search(q) and kind_of(q)):
            art = studio.get(principal, active)
            if _REFRESH.search(q):
                steps = studio.steps_of(principal, active)
                if not steps:
                    return {"response": _reply("This one was built from earlier results, so there's nothing to re-read. "
                                               "Ask for a new one from the app you want.", art), "studio_artifact_id": active}
                res, calls = _read(turn, steps)
                rows, grounding = studio.rows_from(calls)
                fresh = studio.compose(art["type"], art["spec"]["title"], rows)
                ops = studio.diff(art["spec"], fresh)
                if not ops:
                    return {"response": _reply(f"“{art['title']}” is already up to date.", art), "studio_artifact_id": active}
                art = studio.patch(principal, active, ops, author="cosmo", note="Refreshed with live data", grounding=grounding)
                return {"response": _reply(f"Refreshed “{art['title']}” (version {art['version']}, {len(ops)} change(s)).", art,
                                           sources=res), "studio_artifact_id": active}
            ops = studio.ops_from_text(art, q)
            if not ops:
                return {"response": _reply("I couldn't tell what to change. Try “rename it to …”, “remove slide 2”, "
                                           "“add a section about … : …” or “refresh”, or edit it directly in Studio.", art),
                        "studio_artifact_id": active}
            art = studio.patch(principal, active, ops, author="human", note=q[:120])
            return {"response": _reply(f"Updated “{art['title']}” (version {art['version']}).", art), "studio_artifact_id": active}
        # 2. a new artifact
        kind = kind_of(q) or "docs"
        dq = _data_question(q)
        steps = [] if (not dq or _FROM_HERE.fullmatch(dq)) else _steps(dq, scope, chat)
        res, calls = _read(turn, steps) if steps else ({}, [])
        rows, grounding = studio.rows_from(calls)
        if not rows and (not steps or _FROM_HERE.search(dq or "this")):
            rows, grounding = studio.rows_from_entities(chat.get("entities") or [])
            steps = []
        if not rows:
            msg = (res.get("answer") if res and res.get("special_state") in ("access_restricted",) else "") or \
                  ("I didn't find anything to build it from. Tell me what to use, e.g. “slides of my open GitHub issues” "
                   "or “a dashboard of my meetings this week”.")
            return {"response": _reply(msg, None)}
        art = studio.create(principal, kind, _title(kind, dq, rows), studio.compose(kind, _title(kind, dq, rows), rows),
                            grounding, steps)
        noun = {"docs": "doc", "slides": "slide deck", "dashboard": "dashboard", "web": "web preview"}[kind]
        srcs = ", ".join(sorted({_APP_NAMES.get(r["source"].lower(), r["source"].title()) for r in rows}))
        return {"response": _reply(f"Made a {noun}, “{art['title']}”, from {len(rows)} live item(s) ({srcs}). It's open in Studio: "
                                   "edit it there or tell me what to change.", art, sources=res), "studio_artifact_id": art["artifact_id"]}
    except StudioError as e:
        return {"response": _reply(str(e), None), "studio_artifact_id": active}


def _read(turn: dict[str, Any], steps: list[dict[str, Any]]) -> tuple[dict[str, Any], list]:
    """Read the steps through the normal live path (permission checks, Code Mode for several calls)."""
    turn["calls"] = []
    res = turn["engine"](steps, code_mode=len(steps) >= 2) or {}
    return res, list(turn.get("calls") or [])


def build():
    return _domain.build(NAME, TOOLS, act=_act)
