"""Live GitLab REST API Client (Idempotent Issue Creation) + X-Gitlab-Token Webhook Handler."""
import hmac
import json
from typing import Any

from backend.connectors import gitflow
from backend.connectors.common import http_json, idempotency_key, make_contract_envelope
from backend.core.config import get_config
from backend.core.dual_memory import record_live_event
from backend.core.store import append_audit, claim_event_idempotency, emit, record_event_idempotency_result


def create_sync_issue(cr_id: str, title: str, description: str) -> dict[str, Any]:
    """Create a downstream GitLab sync issue deterministically once per CR + project (idempotent on retry)."""
    cfg = get_config()
    project_key = cfg.gitlab_project_id or "local-kestrel-kr1"
    ev_hash = idempotency_key("gitlab_issue", cr_id, project_key)
    is_new, prior = claim_event_idempotency(ev_hash, "gitlab", "create_issue")
    if not is_new:
        return {"ok": True, "deduplicated": True, "issue": prior}

    if cfg.gitlab_live_configured:
        url = f"{cfg.gitlab_base_url.rstrip('/')}/api/v4/projects/{cfg.gitlab_project_id}/issues"
        _, res = http_json(
            "POST",
            url,
            headers={"PRIVATE-TOKEN": cfg.gitlab_api_token, "Idempotency-Key": ev_hash},
            body={"title": title, "description": f"{description}\n\nLinked CR/Ref: `{cr_id}`\nIdempotency: `{ev_hash[:12]}`"},
        )
        append_audit("system", "gitlab", "create_issue", cr_id, "ALLOW", f"Opened live GitLab issue for {cr_id}")
        emit("gitlab", f"GitLab API opened downstream sync issue for {cr_id}")
        record_event_idempotency_result(ev_hash, res if isinstance(res, dict) else {"raw": str(res)})
        return {"ok": True, "deduplicated": False, "mode": "gitlab_api", "issue": res}

    issue = gitflow.open_issue(title, description)
    record_event_idempotency_result(ev_hash, issue)
    return {"ok": True, "deduplicated": False, "mode": "local_seeded", "issue": issue}


def handle_webhook(headers: dict[str, Any], raw_body: bytes) -> dict[str, Any]:
    """Validate X-Gitlab-Token header, deduplicate event, and record MR/Issue updates to Live Context & Audit."""
    cfg = get_config()
    token_hdr = ""
    event_hdr = ""
    for k, v in (headers.items() if hasattr(headers, "items") else []):
        low = str(k).lower()
        if low == "x-gitlab-token":
            token_hdr = str(v).strip()
        elif low == "x-gitlab-event":
            event_hdr = str(v).strip()

    if cfg.gitlab_webhook_secret:
        if not hmac.compare_digest(token_hdr, cfg.gitlab_webhook_secret):
            raise PermissionError("Invalid X-Gitlab-Token webhook secret")

    payload = json.loads(raw_body.decode("utf-8") or "{}")
    attrs = payload.get("object_attributes") or {}
    obj_kind = str(payload.get("object_kind") or event_hdr or "push")
    obj_id = str(attrs.get("iid") or attrs.get("id") or payload.get("after") or "0")
    ev_hash = idempotency_key("gitlab_webhook", obj_kind, obj_id, str(attrs.get("state", "")), str(attrs.get("updated_at", "")))
    is_new, prior = claim_event_idempotency(ev_hash, "gitlab", obj_kind)
    if not is_new:
        return {"ok": True, "deduplicated": True, "prior": prior}

    resource = f"gitlab:{obj_kind}!{obj_id}"
    envelope = make_contract_envelope(
        source="gitlab",
        actor_id="role_systems_ai",
        project_scope=str((payload.get("project") or {}).get("path_with_namespace", "kestrel-kr1")),
        clearance_tier="engineering",
        resource_id=resource,
        approval_required=False,
        payload=payload,
    )
    record_live_event(
        f"GL-{ev_hash[:6].upper()}",
        "gitlab",
        obj_kind,
        resource,
        {"title": attrs.get("title", ""), "state": attrs.get("state", ""), "action": attrs.get("action", "")},
        str(attrs.get("state", "Received")),
    )
    append_audit("role_systems_ai", "space_systems_ai", "gitlab_webhook", resource, "ALLOW", f"Processed GitLab {obj_kind} ({attrs.get('state', 'ok')})")
    emit("gitlab", f"GitLab webhook ({obj_kind}): {attrs.get('title', resource)} [{attrs.get('state', 'updated')}]")
    record_event_idempotency_result(ev_hash, {"resource": resource, "state": attrs.get("state", "")})
    return {"ok": True, "deduplicated": False, "envelope": envelope}
