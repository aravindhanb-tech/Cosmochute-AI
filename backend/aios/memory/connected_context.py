"""Connected Context: live pointers to the people, Teams chats, meetings, documents, repositories and WayPoint items a
person has worked with, so later turns can refer back to them.

  * Pointers only (kind, source, reference, title, link): never message text or file contents.
  * Recorded only from what the person's own tool reads returned, under their own sign-in.
  * Filtered at query time, fail closed: a pointer is visible to its owner (or to Entra groups it was explicitly shared
    with), and only while the person can still use the tool that read it. Losing access hides it immediately.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

from backend.aios.memory import store

_KIND = {"meeting": "meeting", "thread": "teams_chat", "group": "teams_chat", "person": "person", "pr": "pull_request",
         "issue": "issue", "mr": "merge_request", "run": "ci_run", "pipeline": "ci_run", "waypoint": "waypoint_item",
         "cr": "waypoint_item", "project": "waypoint_item", "document": "document"}
_SOURCE = (("teams.", "teams"), ("people.", "teams"), ("calendar.", "calendar"), ("sharepoint.", "sharepoint"),
           ("documents", "documents"), ("index.", "documents"), ("github.", "github"), ("gitlab.", "gitlab"),
           ("waypoint.", "waypoint"))
# which pointer kinds each domain sub-graph works with
DOMAIN_KINDS = {"m365_teams": {"person", "teams_chat", "meeting"}, "sharepoint_rag": {"document"},
                "git_engineering": {"issue", "pull_request", "merge_request", "ci_run", "repository"},
                "waypoint_ops": {"waypoint_item", "document"}}


def _now() -> str:
    from backend.core.store import now

    return now()


def _source(tool: str) -> str:
    return next((s for p, s in _SOURCE if tool.startswith(p)), tool.split(".")[0])


def pointers_from(calls: Iterable[tuple[str, dict[str, Any], Any]]) -> list[dict[str, Any]]:
    """Pointers from one turn's tool results (as session_state normalizes them: references, no bodies)."""
    from backend.aios import session_state

    out = []
    for tool, _args, result in calls or []:
        for e in session_state.entities_from(tool, result):
            kind = _KIND.get(e.get("kind", ""))
            if not kind or not e.get("ref"):
                continue
            out.append({"kind": kind, "source": _source(tool), "ref": str(e["ref"])[:300], "title": str(e.get("title") or "")[:160],
                        "url": str(e.get("url") or "")[:500], "required_tool": tool})
    return out


def record(owner_audit_id: str, pointers: list[dict[str, Any]], acl_groups: list[str] | None = None) -> int:
    """Store or refresh pointers for their owner. Returns how many were written."""
    if not owner_audit_id:
        return 0
    d, now, n = store.db(), _now(), 0
    for p in pointers:
        eid = hashlib.sha256(f"{owner_audit_id}|{p['source']}|{p['kind']}|{p['ref']}".encode()).hexdigest()[:32]
        have = d.rows("select seen_count from connected_context_entities where entity_id = ?", (eid,))
        if have:
            d.execute("update connected_context_entities set title = ?, url = ?, required_tool = ?, seen_count = seen_count + 1, "
                      "last_seen = ? where entity_id = ?", (p["title"], p["url"], p["required_tool"], now, eid))
        else:
            d.execute("insert into connected_context_entities (entity_id, owner_audit_id, kind, source, ref, title, url, required_tool, "
                      "acl_groups, seen_count, first_seen, last_seen, vec) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (eid, owner_audit_id, p["kind"], p["source"], p["ref"], p["title"], p["url"], p["required_tool"],
                       json.dumps(sorted(set(acl_groups or []))), 1, now, now, d.vec_param(store.embed(f"{p['kind']} {p['title']}"))))
        n += 1
    _graph(owner_audit_id, pointers)
    return n


def _graph(owner: str, pointers: list[dict[str, Any]]) -> None:
    """One episode per recorded turn; each item is linked to the app it lives in (pointers only, never bodies)."""
    if not pointers:
        return
    try:
        from backend.aios.memory import temporal_graph

        g = temporal_graph.graph()
        ep = g.add_episode(owner, "connected_context", ref=",".join(sorted({p["source"] for p in pointers}))[:200])
        for p in pointers[:50]:
            g.assert_fact(owner, f"{p['kind']}:{p['ref']}", "lives_in", p["source"], episode_id=ep, object_entity=True,
                          subject_kind=p["kind"])
    except Exception:
        import logging

        logging.getLogger("cosmo.memory").exception("temporal graph mirror failed")


def resolve(principal: Any, query: str = "", *, kinds: set[str] | None = None, limit: int = 8) -> list[dict[str, Any]]:
    """Pointers this person may see right now, most relevant first. Nothing without a signed-in principal."""
    from backend.aios import capabilities

    audit = getattr(principal, "audit_id", "") or ""
    if not audit:
        return []
    groups = set(getattr(principal, "groups", ()) or ())
    usable = capabilities.usable_tools(principal)
    d = store.db()
    rows = d.rows("select * from connected_context_entities where owner_audit_id = ? or acl_groups != ? "
                  "order by last_seen desc limit 500", (audit, "[]"))
    qv = store.embed(query) if query else []
    out = []
    for r in rows:
        if r["owner_audit_id"] != audit and not (groups & set(r.get("acl_groups") or [])):
            continue                                   # someone else's pointer, not shared with this person's groups
        if r["required_tool"] not in usable:
            continue                                   # access to that app is gone: hide it (fail closed)
        if kinds and r["kind"] not in kinds:
            continue
        rel = store.cosine(qv, r.get("vec") or []) if qv else 0.0
        out.append({"kind": r["kind"], "source": r["source"], "ref": r["ref"], "title": r["title"], "url": r["url"],
                    "seen": r["seen_count"], "last_seen": r["last_seen"], "score": round(rel + min(r["seen_count"], 5) * 0.02, 4)})
    out.sort(key=lambda x: x["last_seen"], reverse=True)      # most recent first among equals
    out.sort(key=lambda x: -x["score"])
    return out[:limit]


def forget_owner(owner_audit_id: str) -> None:
    store.db().execute("delete from connected_context_entities where owner_audit_id = ?", (owner_audit_id,))
