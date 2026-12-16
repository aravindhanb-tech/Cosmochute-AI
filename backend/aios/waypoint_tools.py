"""READ tools over live WayPoint for the signed-in user: the projects they belong to and a requirement search.

When the user signed in to WayPoint (Connect tools), every call runs as their own WayPoint account, so WayPoint itself
decides which projects they see. Otherwise access is WayPoint project membership matched to the Microsoft account,
read through Cosmo's service account; if that can't be read, nothing is shown (fail-closed) and the reason says why.
"""

from __future__ import annotations

import re
from typing import Any

from backend.aios import acl as acl_mod
from backend.aios.identity import visible
from backend.aios.workflows import Skipped
from backend.core.store import append_audit


SIGN_IN = ("Sign in to WayPoint first: open Connect tools, choose WayPoint and sign in with your WayPoint account. "
           "Cosmo then shows exactly the projects WayPoint gives you.")


def _membership_or_explain() -> dict[str, Any]:
    m = acl_mod.waypoint_membership()
    if not (m or {}).get("ok"):
        raise Skipped(SIGN_IN)
    return m


def _as_user(ctx: Any) -> bool:
    from backend.connectors import waypoint_session

    return waypoint_session.connected(getattr(ctx, "actor_id", "") or "")


def _user_api(ctx: Any, path: str) -> tuple[int, Any]:
    from backend.connectors import waypoint_session

    try:
        return waypoint_session.api(ctx.actor_id, "GET", path)
    except waypoint_session.NotSignedIn as e:
        raise Skipped(str(e)) from e


def _projects(ctx: Any) -> list[dict[str, Any]]:
    from backend.connectors import waypoint_client

    if _as_user(ctx):
        status, res = _user_api(ctx, "/projects")
        if status != 200 or not isinstance(res, list):
            raise Skipped(f"WayPoint didn't return your projects (HTTP {status}).")
        if not res:
            raise Skipped("Your WayPoint account isn't a member of any project yet.")
        alias = {v: k for k, v in waypoint_client._project_map().items()}
        return [{"id": str(p.get("id")), "name": p.get("name", ""), "alias": alias.get(str(p.get("id")), ""),
                 "description": (p.get("description") or "")[:200]} for p in res]
    _membership_or_explain()
    status, res = waypoint_client._api("GET", "/projects")
    if status != 200 or not isinstance(res, list):
        raise Skipped(f"WayPoint didn't return projects (HTTP {status}).")
    alias = {v: k for k, v in waypoint_client._project_map().items()}
    out = []
    for p in res:
        pid = str(p.get("id"))
        if visible(acl_mod.waypoint_project_acl(pid), ctx.principal.ids):
            out.append({"id": pid, "name": p.get("name", ""), "alias": alias.get(pid, ""), "description": (p.get("description") or "")[:200]})
    if not out:
        raise Skipped("WayPoint doesn't list your account as a member of any project.")
    return out


def _requirements(pid: str, ctx: Any = None) -> list[dict[str, Any]]:
    from backend.connectors import waypoint_client

    if ctx is not None and _as_user(ctx):
        status, res = _user_api(ctx, f"/projects/{pid}/requirements")
    else:
        status, res = waypoint_client._api("GET", f"/projects/{pid}/requirements")
    return waypoint_client._flatten(res) if status == 200 and isinstance(res, list) else []


def _req_view(r: dict[str, Any], project: str) -> dict[str, Any]:
    return {"req_id": r.get("req_id", ""), "title": r.get("title", ""), "project": project,
            "shall": (r.get("shall_statement") or "")[:300], "type": r.get("req_type") or "",
            "verification": r.get("verification_status") or "", "compliance": r.get("compliance_status") or "",
            "methods": r.get("verification_methods") or [], "updated_at": r.get("updated_at") or ""}


_VERIFIED = {"verified", "passed", "closed"}


def waypoint_projects(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    projects = _projects(ctx)
    for p in projects:
        reqs = _requirements(p["id"], ctx)
        p["requirements"] = len(reqs)
        p["verified"] = sum(1 for r in reqs if str(r.get("verification_status") or "").lower() in ("verified", "passed", "closed"))
    append_audit(ctx.principal.audit_id, "aios", "read:waypoint_projects", "waypoint", "ALLOW", f"{len(projects)} project(s)")
    return {"projects": projects}


def waypoint_search(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    q = str(args.get("query") or "").strip()
    want_project = str(args.get("project") or "").lower()
    status_f = str(args.get("verification_status") or "").lower()
    unverified = bool(args.get("unverified"))
    terms = [t for t in re.findall(r"[a-z0-9][a-z0-9-]{1,}", q.lower()) if t not in {"the", "and", "for", "with", "requirement", "requirements", "req", "reqs"}]
    hits = []
    for p in _projects(ctx):
        if want_project and want_project not in (p["name"] + " " + p["alias"]).lower():
            continue
        for r in _requirements(p["id"], ctx):
            hay = " ".join(str(r.get(k) or "") for k in ("req_id", "title", "shall_statement", "rationale", "req_type")).lower()
            if status_f and status_f not in str(r.get("verification_status") or "").lower():
                continue
            if unverified and str(r.get("verification_status") or "").lower() in _VERIFIED:
                continue
            score = sum(1 for t in terms if t in hay) if terms else 1
            if score:
                hits.append((score, _req_view(r, p["name"])))
    if args.get("recent"):                                    # "the latest ones": newest change first
        hits.sort(key=lambda x: x[1].get("updated_at") or "", reverse=True)
    else:
        hits.sort(key=lambda x: (-x[0], x[1]["req_id"]))
    out = [h for _, h in hits[: int(args.get("limit") or 12)]]
    append_audit(ctx.principal.audit_id, "aios", "read:waypoint_search", f"query:{q[:60]}", "ALLOW", f"{len(out)} match(es)")
    shown_project = next((p["name"] for p in _projects(ctx) if want_project and want_project in (p["name"] + " " + p["alias"]).lower()), "")
    return {"query": q, "requirements": out, "total": len(hits), "project": shown_project, "unverified": unverified,
            "recent": bool(args.get("recent"))}


def _project_filter(ctx: Any, want: str) -> list[dict[str, Any]]:
    want = (want or "").lower().strip()
    return [p for p in _projects(ctx) if not want or want in (p["name"] + " " + p.get("alias", "")).lower()]


def waypoint_change_requests(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Change requests (deviations / waivers) in your WayPoint projects, newest first, read live as you."""
    out, errors = [], []
    projs = _project_filter(ctx, str(args.get("project") or ""))
    for p in projs:
        if _as_user(ctx):
            status, res = _user_api(ctx, f"/projects/{p['id']}/change-requests")
        else:
            status, res = waypoint_client._api("GET", f"/projects/{p['id']}/change-requests")
        if status != 200 or not isinstance(res, list):
            errors.append(f"{p['name']}: WayPoint returned {status}")
            continue
        for cr in res:
            out.append({"crn_id": cr.get("crn_id") or f"CRN-{cr.get('crn_number')}", "requirement_id": cr.get("requirement_id") or "",
                        "change_type": cr.get("change_type") or "", "reason": (cr.get("reason") or "")[:240],
                        "project": p["name"], "created_at": cr.get("created_at") or "", "product": cr.get("product_name") or ""})
    out.sort(key=lambda c: c["created_at"], reverse=True)
    append_audit(ctx.principal.audit_id, "aios", "read:waypoint_change_requests", "waypoint", "ALLOW", f"{len(out)} CR(s)")
    return {"change_requests": out[: int(args.get("limit") or 15)], "total": len(out), "projects_checked": len(projs),
            "project": projs[0]["name"] if args.get("project") and len(projs) == 1 else "", "errors": errors}


def waypoint_recent(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    """What changed lately in WayPoint: recently updated requirements and newest change requests."""
    reqs = []
    for p in _project_filter(ctx, str(args.get("project") or "")):
        reqs += [_req_view(r, p["name"]) for r in _requirements(p["id"], ctx)]
    reqs.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    crs = waypoint_change_requests(ctx, {"project": args.get("project"), "limit": 5})
    return {"requirements": reqs[: int(args.get("limit") or 8)], "change_requests": crs["change_requests"],
            "total_requirements": len(reqs), "project": crs.get("project") or "", "recent": True, "query": "", "unverified": False}
