import hashlib
import hmac
import json
import time
from typing import Any

from backend.connectors import waypoint as local_wp
from backend.connectors.common import http_json, idempotency_key, make_contract_envelope
from backend.core import dual_memory, planner_harness, policy_gate
from backend.core.config import get_config
from backend.core.store import (
    append_audit,
    claim_event_idempotency,
    emit,
    primary_role_id,
    record_event_idempotency_result,
    user,
)


_TOKEN_CACHE: dict[str, Any] = {"token": "", "expires": 0.0}
_TOKEN_TTL_SECONDS = 25 * 60  # WayPoint access tokens default to 30 minutes


def _service_token(force_refresh: bool = False) -> str:
    """Static WAYPOINT_SERVICE_TOKEN, else log in as the WayPoint service account (POST /auth/login)."""
    cfg = get_config()
    if cfg.waypoint_service_token:
        return cfg.waypoint_service_token
    if not force_refresh and _TOKEN_CACHE["token"] and time.time() < _TOKEN_CACHE["expires"]:
        return _TOKEN_CACHE["token"]
    status, res = http_json(
        "POST",
        f"{cfg.waypoint_api_url.rstrip('/')}/auth/login",
        body={"email": cfg.waypoint_service_email, "password": cfg.waypoint_service_password},
    )
    if status != 200 or not isinstance(res, dict) or not res.get("access_token"):
        raise PermissionError(f"WayPoint service-account login failed (HTTP {status})")
    _TOKEN_CACHE.update(token=res["access_token"], expires=time.time() + _TOKEN_TTL_SECONDS)
    return _TOKEN_CACHE["token"]


def _headers(extra: dict[str, str] | None = None, force_refresh: bool = False) -> dict[str, str]:
    h = {"Authorization": f"Bearer {_service_token(force_refresh)}"}
    if extra:
        h.update(extra)
    return h


def _api(method: str, path: str, body: dict[str, Any] | None = None, extra: dict[str, str] | None = None) -> tuple[int, Any]:
    """Call the WayPoint API; on 401 re-login once (token expired or rotated)."""
    url = f"{get_config().waypoint_api_url.rstrip('/')}{path}"
    status, res = http_json(method, url, headers=_headers(extra), body=body)
    if status == 401 and not get_config().waypoint_service_token:
        status, res = http_json(method, url, headers=_headers(extra, force_refresh=True), body=body)
    return status, res


def _api_as(actor_id: str, method: str, path: str, body: dict[str, Any] | None = None,
            extra: dict[str, str] | None = None) -> tuple[int, Any]:
    """As the signed-in user's own WayPoint account when they connected it, else the service account."""
    from backend.connectors import waypoint_session

    if actor_id and waypoint_session.connected(actor_id):
        return waypoint_session.api(actor_id, method, path, body, extra)
    return _api(method, path, body, extra)


def find_requirement_as_user(actor_id: str, req_id: str) -> dict[str, Any] | None:
    """Search every project WayPoint shows this user (their own WayPoint access) for a requirement id."""
    from backend.connectors import waypoint_session

    status, projects = waypoint_session.api(actor_id, "GET", "/projects")
    if status != 200 or not isinstance(projects, list):
        return None
    for p in projects:
        pid = str(p.get("id"))
        s2, reqs = waypoint_session.api(actor_id, "GET", f"/projects/{pid}/requirements")
        if s2 != 200 or not isinstance(reqs, list):
            continue
        hit = next((r for r in _flatten(reqs) if str(r.get("req_id", "")).upper() == req_id.upper()), None)
        if hit:
            return {**hit, "access_group": _project_group(pid), "waypoint_project_id": pid, "project_name": p.get("name", "")}
    return None


def _project_map() -> dict[str, str]:
    """WAYPOINT_PROJECT_MAP='ALIAS=<uuid>,ALIAS2=<uuid>' -> {alias: uuid}."""
    out: dict[str, str] = {}
    for pair in get_config().waypoint_project_map.split(","):
        if "=" in pair:
            alias, uid = pair.split("=", 1)
            out[alias.strip()] = uid.strip()
    return out


def _resolve_project(project_id: str) -> str:
    """Translate a Cosmo project alias to the WayPoint project UUID; UUIDs pass through."""
    return _project_map().get(project_id, project_id)


def _project_group(project_id: str) -> str:
    """Access group for a project: 'restricted' if listed in WAYPOINT_RESTRICTED_PROJECTS (alias or UUID)."""
    restricted = {p.strip() for p in get_config().waypoint_restricted_projects.split(",") if p.strip()}
    pmap = _project_map()
    restricted_ids = restricted | {pmap.get(r, r) for r in restricted}
    return "restricted" if project_id in restricted_ids else "general"


def _flatten(reqs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """WayPoint nests child requirements under `children`; flatten for lookup."""
    out: list[dict[str, Any]] = []
    for r in reqs:
        out.append(r)
        out.extend(_flatten(r.get("children") or []))
    return out


def check_project_member(actor_id: str, project_id: str = "") -> bool:
    """Verify the project exists for the service account via GET /projects on live WayPoint, else local RBAC."""
    actor = user(actor_id)
    cfg = get_config()
    if not cfg.waypoint_api_live:
        return bool(actor.get("groups"))
    status, res = _api("GET", "/projects")
    if status == 200 and isinstance(res, list):
        target = _resolve_project(project_id)
        return any(str(p.get("id")) == target or str(p.get("name")) == str(project_id) for p in res)
    return False


def get_requirement(req_id: str, actor_id: str, project_id: str = "") -> dict[str, Any] | None:
    """Fetch a requirement from live WayPoint (`GET /projects/{id}/requirements`) or local fallback.

    Live mode searches the given project first, then every mapped project, and fails closed when the
    requirement lives in a project whose access group the actor lacks (listed in WAYPOINT_RESTRICTED_PROJECTS).
    """
    ident = policy_gate.resolve_identity(actor_id)
    cfg = get_config()
    if cfg.waypoint_api_live:
        mapped = list(_project_map().values())
        first = _resolve_project(project_id) if project_id else (mapped[0] if mapped else "")
        candidates = [p for p in [first] + [u for u in mapped if u != first] if p]
        for pid in candidates:
            status, res = _api("GET", f"/projects/{pid}/requirements")
            if status != 200 or not isinstance(res, list):
                continue
            req = next((r for r in _flatten(res) if str(r.get("req_id", "")).upper() == req_id.upper()), None)
            if req:
                group = _project_group(pid)
                if group not in ident.groups:
                    raise PermissionError(f"Fail-closed: {ident.role} cannot read requirement {req_id}")
                return {**req, "access_group": group, "waypoint_project_id": pid}
        return None

    wp = dual_memory.load_waypoint_state()
    req = next((r for r in wp.get("requirements", []) if r["req_id"].upper() == req_id.upper()), None)
    if req and req.get("access_group", "general") not in ident.groups:
        raise PermissionError(f"Fail-closed: {ident.role} cannot read requirement {req_id}")
    return req


def create_crn(
    actor_id: str,
    requirement_id: str,
    change_type: str = "deviation",
    reason: str = "",
    project_id: str = "",
) -> dict[str, Any]:
    """Create a Deviation or Waiver CRN (`POST /projects/{id}/change-requests`). WayPoint itself
    enforces whether the connected account may do this (a 403 comes back as-is)."""
    cfg = get_config()
    if cfg.waypoint_api_live:
        key = idempotency_key("waypoint_crn", project_id, requirement_id, change_type, reason[:64])
        pid = _resolve_project(project_id)
        status, res = _api_as(
            actor_id,
            "POST",
            f"/projects/{pid}/change-requests",
            body={"requirement_id": requirement_id, "change_type": change_type, "reason": reason},
            extra={"Idempotency-Key": key},
        )
        if status == 201 and isinstance(res, dict):
            append_audit(actor_id, "waypoint", "create_crn", f"waypoint:{requirement_id}", "ALLOW",
                         f"CRN {res.get('crn_number')} ({change_type}) created in WayPoint project {pid}")
            emit("waypoint", f"WayPoint CRN {res.get('crn_number')} raised on {requirement_id}")
        return res if isinstance(res, dict) else {"raw": res, "status": status}
    return local_wp.submit_crn(actor_id, requirement_id, change_type, reason, project_id)


def create_draft_cr(actor_id: str, payload: dict[str, Any], idem_key: str | None = None) -> dict[str, Any]:
    """Create CRN in live WayPoint (`POST /projects/{id}/change-requests`) or pre-stage locally."""
    cfg = get_config()
    if cfg.waypoint_api_live:
        project_id = str(payload.get("project_id") or "")
        return create_crn(
            actor_id=actor_id,
            requirement_id=str(payload.get("req_id") or payload.get("requirement_id") or ""),
            change_type=str(payload.get("change_type") or "deviation"),
            reason=str(payload.get("reason") or payload.get("title") or "Deviation flagged by Cosmo Assistant"),
            project_id=project_id,
        )

    return local_wp.stage_change_request(
        cr_id=payload["cr_id"],
        title=payload["title"],
        req_id=payload["req_id"],
        artifact=payload["artifact"],
        staged_by=actor_id,
        diff=payload["diff"],
        physics_checks=payload.get("physics_checks", {}),
        access_group=payload.get("access_group", "general"),
    )


def commit_cr(cr_id: str, approver_id: str, comment: str = "", audit_hash: str = "") -> dict[str, Any]:
    """Approve/decide a staged CRN locally (WayPoint v4.0.0 exposes no remote CRN approval endpoint)."""
    cfg = get_config()
    if cfg.waypoint_api_live:
        # WayPoint v4.0.0 only exposes GET/POST/DELETE on change-requests (no approval transition endpoint);
        # record the sign-off in Cosmo Assistant audit ledger and emit notification.
        actor = user(approver_id)
        append_audit(
            approver_id,
            actor.get("team_space", "default"),
            "waypoint_crn_signoff",
            f"waypoint:{cr_id}",
            "ALLOW",
            comment or f"Signed off for WayPoint {cr_id} (requirements updated via Excel import)",
        )
        return {"ok": True, "cr_id": cr_id, "note": "Recorded sign-off; WayPoint requirements update via Excel import."}
    return local_wp.decide_change_request(approver_id, cr_id, "approve", comment)


def handle_webhook(headers: dict[str, Any], raw_body: bytes) -> dict[str, Any]:
    """Receive WayPoint webhook or delta event, verify HMAC, enforce idempotency, and invoke Continuous Planner."""
    cfg = get_config()
    sig_header = ""
    for k, v in (headers.items() if hasattr(headers, "items") else []):
        if str(k).lower() == "x-waypoint-signature":
            sig_header = str(v).strip()
            break

    if cfg.waypoint_webhook_secret:
        expected = hmac.new(cfg.waypoint_webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig_header.replace("sha256=", ""), expected):
            raise PermissionError("Invalid X-WayPoint-Signature header")

    payload = json.loads(raw_body.decode("utf-8") or "{}")
    event_id = str(payload.get("event_id") or hashlib.sha256(raw_body).hexdigest())
    ev_hash = idempotency_key("waypoint_webhook", event_id)
    is_new, prior = claim_event_idempotency(ev_hash, "waypoint", str(payload.get("event_type", "requirement_updated")))
    if not is_new:
        return {"ok": True, "deduplicated": True, "prior": prior}

    actor_id = str(payload.get("actor_id") or primary_role_id())
    req_id = str(payload.get("req_id", ""))
    envelope = make_contract_envelope(
        source="waypoint",
        actor_id=actor_id,
        project_scope=str(payload.get("project_id") or ""),
        clearance_tier=str(payload.get("access_group") or "general"),
        resource_id=req_id,
        approval_required=True,
        payload=payload,
    )
    if payload.get("artifact") and payload.get("step_content"):
        res = planner_harness.run_continuous_critic(
            actor_id=actor_id,
            trigger_type="cad_upload",
            artifact_name=str(payload["artifact"]),
            step_content=str(payload["step_content"]),
        )
    else:
        res = {"ok": True, "staged_cr": None, "message": "Event recorded; no CAD file attached to check."}
    record_event_idempotency_result(ev_hash, {"staged_cr": (res.get("staged_cr") or {}).get("cr_id")})
    append_audit(actor_id, "waypoint_webhook", "ingest_event", envelope["resource_id"], "ALLOW", f"Webhook {event_id} processed")
    emit("waypoint", f"Live WayPoint event {payload.get('event_type', 'requirement_updated')} processed for {envelope['resource_id']}")
    return {"ok": True, "deduplicated": False, "envelope": envelope, "critic": res}
