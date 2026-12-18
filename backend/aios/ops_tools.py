"""Changes the event-driven workflows propose. Each is a WRITE: staged with a preview of exactly what will be posted,
and committed only after the person's Inspect Diff -> Approve & Commit (idempotency key from the approval row).

  gitlab.mr_discussion   a new discussion on a merge request (Scenario 2: the spec it implements changed)
  gitlab.create_issue    a GitLab issue from a Teams thread, linked to the WayPoint items it names (Scenario 3);
                         the links are recorded in Cosmo's digital thread and temporal graph (never in Procedural Memory)
"""

from __future__ import annotations

import re
from typing import Any

_IDS = re.compile(r"\b(?:REQ|CR|CRN|VER|TC)-[A-Z0-9-]*\d+\b|\b[A-Z]{2,5}-[A-Z]{2,5}-\d{1,4}\b")


def _gl():
    from backend.connectors import gitlab_client

    if not gitlab_client.configured():
        raise PermissionError("GitLab isn't connected for you.")
    return gitlab_client


def ids_in(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).upper() for m in _IDS.finditer(text or "")))


# ---------------------------------------------------------------- gitlab.mr_discussion

def mr_discussion_preview(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    body = str(p.get("body") or "").strip()
    if not body:
        return {"blocked": "There's nothing to post."}
    n = int(p.get("number") or 0)
    if n <= 0:
        return {"blocked": "Which merge request? No number was given."}
    title = str(p.get("mr_title") or "")
    return {"title": f"Comment on GitLab MR !{n}" + (f": {title}" if title else ""), "target": f"merge request !{n}",
            "summary": [["Merge request", f"!{n} {title}".strip()], ["Why", str(p.get("reason") or "")[:200]]],
            "diff": body[:20000]}


def mr_discussion_commit(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    return _gl().create_mr_discussion(int(p["number"]), str(p["body"]))


# ---------------------------------------------------------------- gitlab.create_issue (+ WayPoint links)

def create_issue_preview(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    title = re.sub(r"\s+", " ", str(p.get("title") or "")).strip()[:200]
    if not title:
        return {"blocked": "The issue needs a title."}
    desc = str(p.get("description") or "")[:20000]
    wp = [str(x).upper() for x in p.get("waypoint_ids") or []] or ids_in(f"{title}\n{desc}")
    p["waypoint_ids"] = wp
    return {"title": f"Create GitLab issue: {title}", "target": "GitLab issue" + (f" linked to {', '.join(wp[:5])}" if wp else ""),
            "summary": [["Title", title], ["Labels", ", ".join(p.get("labels") or []) or "none"],
                        ["Linked WayPoint items", ", ".join(wp) or "none"],
                        ["People", ", ".join(p.get("people") or []) or "none"]],
            "warnings": [] if wp else ["The thread names no WayPoint item, so the issue won't be linked to one."],
            "diff": f"# {title}\n\n{desc}"}


def create_issue_commit(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import git_tools

    res = _gl().create_issue(str(p["title"]), str(p.get("description") or ""), list(p.get("labels") or []))
    wp = list(p.get("waypoint_ids") or [])
    linked = []
    try:          # the digital thread: issue -> requirement / change request, from the ids the issue names
        r = git_tools.reconcile_gl_issue({"number": res["number"], "title": res.get("title") or p["title"], "state": "open",
                                          "body": f"{p.get('description') or ''}\n{' '.join(wp)}", "html_url": res.get("url") or ""})
        linked = (r.get("ids") or {}).get("requirements", []) + (r.get("ids") or {}).get("change_requests", [])
    except Exception:
        pass
    try:          # who decided what, when: the temporal graph (not Procedural Memory)
        from backend.aios.memory import temporal_graph

        g = temporal_graph.graph()
        owner = ctx.principal.audit_id
        ep = g.add_episode(owner, "thread_to_tracked_work", ref=f"issue:gitlab:{res['number']}")
        for x in wp:
            g.assert_fact(owner, f"issue:gitlab:{res['number']}", f"tracks:{x}", x, episode_id=ep, object_entity=True, subject_kind="issue")
    except Exception:
        pass
    return {**res, "waypoint_links": linked or wp}
