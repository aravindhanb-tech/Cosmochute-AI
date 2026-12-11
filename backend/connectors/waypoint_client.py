"""Live WayPoint Connector Client + Webhook Receiver (falls back to local mock if .env unset)."""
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


def check_project_member(actor_id: str, project_id: str = "KESTREL-KR1") -> bool:
    """Verify project membership against live WayPoint API when configured, else RBAC profile."""
    actor = user(actor_id)
    cfg = get_config()
    if not (cfg.waypoint_api_url and cfg.waypoint_service_token):
        return bool(actor.get("groups"))
    email = actor.get("email") or actor["user_id"]
    url = f"{cfg.waypoint_api_url.rstrip('/')}/api/v1/projects/{project_id}/members?email={email}"
    _, res = http_json("GET", url, headers=_headers())
    if isinstance(res, dict):
        return bool(res.get("allowed", False))
    return False


def get_requirement(req_id: str, actor_id: str) -> dict[str, Any] | None:
    """Fetch requirement from live WayPoint REST API filtered by project_members, or local fallback."""
    ident = policy_gate.resolve_identity(actor_id)
    cfg = get_config()
    if cfg.waypoint_api_url and cfg.waypoint_service_token:
        if not check_project_member(actor_id):
            raise PermissionError(f"Fail-closed: {ident.role} is not in WayPoint project_members")
        url = f"{cfg.waypoint_api_url.rstrip('/')}/api/v1/requirements/{req_id}"
        _, res = http_json("GET", url, headers=_headers({"X-Actor-Email": user(actor_id).get("email", "")}))
        if isinstance(res, dict) and res.get("access_group", "general") not in ident.groups:
            raise PermissionError(f"Fail-closed: {ident.role} cannot read requirement {req_id}")
        return res if isinstance(res, dict) else None

    wp = dual_memory.load_waypoint_state()
    req = next((r for r in wp.get("requirements", []) if r["req_id"].upper() == req_id.upper()), None)
    if req and req.get("access_group", "general") not in ident.groups:
        raise PermissionError(f"Fail-closed: {ident.role} cannot read requirement {req_id}")
    return req


def create_draft_cr(actor_id: str, payload: dict[str, Any], idem_key: str | None = None) -> dict[str, Any]:
    """Create draft CR with Idempotency-Key in live WayPoint API or local store."""
    cfg = get_config()
    key = idem_key or idempotency_key("waypoint_cr", payload.get("cr_id", ""), payload.get("req_id", ""), payload.get("artifact", ""))
    if cfg.waypoint_api_url and cfg.waypoint_service_token:
        url = f"{cfg.waypoint_api_url.rstrip('/')}/api/v1/change-requests"
        _, res = http_json("POST", url, headers=_headers({"Idempotency-Key": key}), body=payload)
        return res if isinstance(res, dict) else {"raw": res}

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
    cfg = get_config()
    if cfg.waypoint_api_url and cfg.waypoint_service_token:
        key = idempotency_key("waypoint_commit", cr_id, approver_id)
        url = f"{cfg.waypoint_api_url.rstrip('/')}/api/v1/change-requests/{cr_id}/commit"
        _, res = http_json(
            "POST",
            url,
            headers=_headers({"Idempotency-Key": key}),
            body={"approver_id": approver_id, "comment": comment, "audit_hash": audit_hash},
        )
        return res if isinstance(res, dict) else {"raw": res}
    return local_wp.decide_change_request(approver_id, cr_id, "approve", comment)


def handle_webhook(headers: dict[str, Any], raw_body: bytes) -> dict[str, Any]:
    """Receive WayPoint webhook, verify HMAC signature, enforce idempotency, and invoke Continuous Planner."""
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
    is_new, prior = claim_event_idempotency(ev_hash, "waypoint", str(payload.get("event_type", "requirement_changed")))
    if not is_new:
        return {"ok": True, "deduplicated": True, "prior": prior}

    actor_id = str(payload.get("actor_id") or "role_3d_cad")
    envelope = make_contract_envelope(
        source="waypoint",
        actor_id=actor_id,
        project_scope=str(payload.get("project_id", "KESTREL-KR1")),
        clearance_tier=str(payload.get("access_group", "general")),
        resource_id=str(payload.get("req_id", "REQ-089")),
        approval_required=True,
        payload=payload,
    )
    emit("waypoint", f"WayPoint webhook received: {envelope['resource_id']} ({payload.get('event_type', 'update')})")
    append_audit(actor_id, "waypoint", "webhook_ingest", envelope["resource_id"], "ALLOW", f"Processed WayPoint event {event_id}")

    res = planner_harness.run_continuous_critic(
        actor_id=actor_id,
        trigger_type=str(payload.get("trigger_type", "eventbridge_cron")),
        artifact_name=str(payload.get("artifact", "Housing_v4.step")),
    )
    out = {"ok": True, "deduplicated": False, "envelope": envelope, "critic": res}
    record_event_idempotency_result(ev_hash, {"workflow": "critic", "trigger": envelope["resource_id"]})
    return out
