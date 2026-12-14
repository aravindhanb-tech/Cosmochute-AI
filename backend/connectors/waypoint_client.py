"""Live WayPoint Connector Client (API v4.0.0 Parity) + Webhook Receiver.

Mirrors the FastAPI + PostgreSQL WayPoint backend architecture:
  - Auth: POST /auth/login (HS256 JWT Bearer) or WAYPOINT_SERVICE_TOKEN
  - Read: GET /projects, /projects/{id}/tree, /projects/{id}/requirements,
          /projects/{id}/interfaces, /projects/{id}/change-requests, /auth/me/allocations
  - Write (admin & se_lead only): POST /projects/{id}/change-requests (CRN deviation/waiver),
          POST /requirements/{id}/comments
Note: Per WayPoint v4.0.0, requirements are read-only in UI (updated via Excel import)
and CRNs do not yet have a remote approval/status endpoint.
"""
import hashlib
import hmac
import json
from typing import Any

from backend.connectors import waypoint as local_wp
from backend.connectors.common import http_json, idempotency_key, make_contract_envelope
from backend.core import dual_memory, planner_harness, policy_gate
from backend.core.config import get_config
from backend.core.store import (
    append_audit,
    claim_event_idempotency,
    emit,
    record_event_idempotency_result,
    user,
)


def _headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    cfg = get_config()
    h = {"Authorization": f"Bearer {cfg.waypoint_service_token}"}
    if extra:
        h.update(extra)
    return h


def check_project_member(actor_id: str, project_id: str = "PRJ-KR1") -> bool:
    """Verify project access via GET /projects on live WayPoint API, else local RBAC."""
    actor = user(actor_id)
    cfg = get_config()
    if not (cfg.waypoint_api_url and cfg.waypoint_service_token):
        return bool(actor.get("groups"))
    url = f"{cfg.waypoint_api_url.rstrip('/')}/projects"
    status, res = http_json("GET", url, headers=_headers())
    if status == 200 and isinstance(res, list):
        return any(str(p.get("id")) == str(project_id) or str(p.get("name")) == str(project_id) for p in res)
    return status == 200


def get_requirement(req_id: str, actor_id: str, project_id: str = "PRJ-KR1") -> dict[str, Any] | None:
    """Fetch requirement from live WayPoint (`GET /projects/{id}/requirements`) or local fallback."""
    ident = policy_gate.resolve_identity(actor_id)
    cfg = get_config()
    if cfg.waypoint_api_url and cfg.waypoint_service_token:
        url = f"{cfg.waypoint_api_url.rstrip('/')}/projects/{project_id}/requirements"
        _, res = http_json("GET", url, headers=_headers())
        if isinstance(res, list):
            req = next((r for r in res if str(r.get("req_id", "")).upper() == req_id.upper()), None)
            if req and req.get("access_group", "general") not in ident.groups:
                raise PermissionError(f"Fail-closed: {ident.role} cannot read requirement {req_id}")
            return req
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
    project_id: str = "PRJ-KR1",
) -> dict[str, Any]:
    """Create a Deviation or Waiver CRN (`POST /projects/{id}/change-requests`) as admin/se_lead."""
    cfg = get_config()
    wp_role = local_wp.wp_role_for(actor_id)
    if wp_role not in ("admin", "se_lead"):
        raise PermissionError(f"WayPoint RBAC ({wp_role}): only admin or se_lead can create CRNs.")
    if cfg.waypoint_api_url and cfg.waypoint_service_token:
        key = idempotency_key("waypoint_crn", project_id, requirement_id, change_type, reason[:64])
        url = f"{cfg.waypoint_api_url.rstrip('/')}/projects/{project_id}/change-requests"
        _, res = http_json(
            "POST",
            url,
            headers=_headers({"Idempotency-Key": key}),
            body={"requirement_id": requirement_id, "change_type": change_type, "reason": reason},
        )
        return res if isinstance(res, dict) else {"raw": res}
    return local_wp.submit_crn(actor_id, requirement_id, change_type, reason, project_id)


def create_draft_cr(actor_id: str, payload: dict[str, Any], idem_key: str | None = None) -> dict[str, Any]:
    """Create CRN in live WayPoint (`POST /projects/{id}/change-requests`) or pre-stage locally."""
    cfg = get_config()
    if cfg.waypoint_api_url and cfg.waypoint_service_token:
        project_id = str(payload.get("project_id") or "PRJ-KR1")
        return create_crn(
            actor_id=actor_id,
            requirement_id=str(payload.get("req_id") or payload.get("requirement_id") or "REQ-089"),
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
    if cfg.waypoint_api_url and cfg.waypoint_service_token:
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

    actor_id = str(payload.get("actor_id") or "role_3d_cad")
    req_id = str(payload.get("req_id", "REQ-089"))
    envelope = make_contract_envelope(
        source="waypoint",
        actor_id=actor_id,
        project_scope=str(payload.get("project_id") or "PRJ-KR1"),
        clearance_tier=str(payload.get("access_group") or "general"),
        resource_id=req_id,
        approval_required=True,
        payload=payload,
    )
    res = planner_harness.run_continuous_critic(
        actor_id=actor_id,
        trigger_type="cad_upload",
        artifact_name=str(payload.get("artifact", "Housing_v4.step")),
    )
    record_event_idempotency_result(ev_hash, {"staged_cr": res.get("staged_cr", {}).get("cr_id")})
    append_audit(actor_id, "waypoint_webhook", "ingest_event", envelope["resource_id"], "ALLOW", f"Webhook {event_id} processed")
    emit("waypoint", f"Live WayPoint event {payload.get('event_type', 'requirement_updated')} processed for {envelope['resource_id']}")
    return {"ok": True, "deduplicated": False, "envelope": envelope, "critic": res}
