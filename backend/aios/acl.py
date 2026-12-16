"""Access lists mirrored from the source tools (no Cosmo-side role tags).

SharePoint  GET /drives/{d}/items/{i}/permissions (delegated): Entra user and group object ids,
            SharePoint site users (by UPN), and organisation-wide sharing links (tenant).
            SharePoint *site groups* have no Entra id, so they can't be verified offline: such grants
            are counted as unverified and are covered by the live re-check at query time instead.
WayPoint    project membership via WayPoint's admin API (service account): member e-mail -> upn:<email>.
GitHub      the connected repository: "github:<owner/repo>".

Whatever cannot be read leaves the access list empty or limited to the account that just proved it
can read the item. An empty list means nobody (fail-closed).
"""

from __future__ import annotations

import time
from typing import Any

_WP_CACHE: dict[str, tuple[float, Any]] = {}


def _ids_from_identity_set(s: dict[str, Any] | None, tid: str) -> tuple[list[str], int]:
    out, unverified = [], 0
    s = s or {}
    if (s.get("user") or {}).get("id"):
        out.append(f"user:{s['user']['id']}")
    if (s.get("group") or {}).get("id"):
        out.append(f"group:{s['group']['id']}")
    login = str((s.get("siteUser") or {}).get("loginName") or "")
    if "|" in login and "@" in login:
        out.append(f"upn:{login.rsplit('|', 1)[-1].lower()}")
    elif s.get("siteUser"):
        unverified += 1
    if s.get("siteGroup"):
        unverified += 1
    return out, unverified


def sharepoint_acl(actor_id: str, drive_id: str, item_id: str, reader_oid: str, tenant_id: str) -> dict[str, Any]:
    from backend.connectors import ms_oauth
    from backend.connectors.ms_oauth import graph, graph_id

    principals: set[str] = {f"user:{reader_oid}"} if reader_oid else set()  # the reader just proved access
    try:
        res = graph(actor_id, "GET", f"/drives/{graph_id(drive_id, 'drive id')}/items/{graph_id(item_id, 'item id')}/permissions")
    except (ms_oauth.GraphError, PermissionError) as e:
        return {"principals": sorted(principals), "source": "reader_only", "unverified": 0,
                "note": f"permissions not readable ({getattr(e, 'status', '')}); visible only to the account that indexed it"}
    unverified = 0
    for p in res.get("value", []):
        for s in [p.get("grantedToV2")] + list(p.get("grantedToIdentitiesV2") or []):
            ids, u = _ids_from_identity_set(s, tenant_id)
            principals.update(ids)
            unverified += u
        scope = ((p.get("link") or {}).get("scope") or "").lower()
        if scope in ("organization", "anonymous") and tenant_id:
            principals.add(f"tenant:{tenant_id}")
    return {"principals": sorted(principals), "source": "graph_permissions", "unverified": unverified}


def can_read_sharepoint_live(actor_id: str, source_ref: str) -> bool:
    """Live re-check under the caller's delegated token. Any error -> False (fail-closed)."""
    from backend.connectors.ms_oauth import graph, graph_id

    try:
        _, d, i = source_ref.split(":", 2)
        graph(actor_id, "GET", f"/drives/{graph_id(d, 'drive id')}/items/{graph_id(i, 'item id')}?$select=id")
        return True
    except Exception:
        return False


def waypoint_membership() -> dict[str, Any]:
    """{'projects': {project_uuid: [upn:<email>, ...]}, 'users': {email: role}} from WayPoint's admin API.
    Cached 5 minutes. Not readable (service account not admin, WayPoint down) -> empty (fail-closed)."""
    hit = _WP_CACHE.get("m")
    if hit and hit[0] > time.time():
        return hit[1]
    from backend.connectors import waypoint_client

    out: dict[str, Any] = {"projects": {}, "users": {}, "ok": False}
    try:
        status, users = waypoint_client._api("GET", "/admin/users")
        if status == 200 and isinstance(users, list):
            for u in users:
                email = str(u.get("email") or "").lower()
                if not email or not u.get("is_active", True):
                    continue
                out["users"][email] = str(u.get("role") or "")
                st, projs = waypoint_client._api("GET", f"/admin/users/{u['id']}/projects")
                if st == 200 and isinstance(projs, list):
                    for pr in projs:
                        out["projects"].setdefault(str(pr.get("id")), []).append(f"upn:{email}")
            out["ok"] = True
    except Exception:
        pass
    _WP_CACHE["m"] = (time.time() + 300, out)
    return out


def waypoint_project_acl(project_id: str) -> list[str]:
    return sorted(set(waypoint_membership()["projects"].get(str(project_id), [])))


def waypoint_user_role(upn: str) -> str:
    """WayPoint's own user role for this account ('' when not a WayPoint user or not readable)."""
    return waypoint_membership()["users"].get((upn or "").lower(), "")
