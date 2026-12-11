"""Live Microsoft SharePoint (Graph API) Client & Webhook Subscription Handler."""
import hashlib
import json
import time
import urllib.parse
from typing import Any

from backend.connectors.common import download_bytes_safe, http_json, idempotency_key, make_contract_envelope
from backend.core import planner_harness, policy_gate
from backend.core.config import get_config
from backend.core.store import append_audit, claim_event_idempotency, emit, record_event_idempotency_result

_TOKEN_CACHE: dict[str, tuple[float, str]] = {}


def get_app_access_token() -> str:
    """Acquire an OAuth 2.0 client_credentials Microsoft Graph token (cached until expiry)."""
    cfg = get_config()
    if not cfg.microsoft_account_configured:
        raise PermissionError("Microsoft Graph credentials (MICROSOFT_TENANT_ID/CLIENT_ID/CLIENT_SECRET) not configured in .env")
    now_ts = time.time()
    cached = _TOKEN_CACHE.get(cfg.microsoft_tenant_id)
    if cached and cached[0] > now_ts + 60:
        return cached[1]

    token_url = f"https://login.microsoftonline.com/{cfg.microsoft_tenant_id}/oauth2/v2.0/token"
    form = urllib.parse.urlencode({
        "client_id": cfg.microsoft_client_id,
        "client_secret": cfg.microsoft_client_secret,
        "scope": "https://graph.microsoft.com/.default",
        "grant_type": "client_credentials",
    }).encode("utf-8")
    _, res = http_json("POST", token_url, headers={"Content-Type": "application/x-www-form-urlencoded"}, body=form)
    if not isinstance(res, dict) or not res.get("access_token"):
        raise PermissionError("Failed to obtain Microsoft Graph access token")
    ttl = int(res.get("expires_in", 3500))
    _TOKEN_CACHE[cfg.microsoft_tenant_id] = (now_ts + ttl, res["access_token"])
    return res["access_token"]


def fetch_drive_item_bytes(drive_item_id: str, drive_id: str | None = None, user_token: str | None = None) -> bytes:
    """Download file content keyed strictly by stable driveItemId without forwarding tokens across SharePoint redirects."""
    cfg = get_config()
    d_id = drive_id or cfg.sharepoint_drive_id
    token = user_token or get_app_access_token()
    meta_url = f"https://graph.microsoft.com/v1.0/drives/{d_id}/items/{drive_item_id}"
    _, meta = http_json("GET", meta_url, headers={"Authorization": f"Bearer {token}"})
    if isinstance(meta, dict) and meta.get("@microsoft.graph.downloadUrl"):
        return download_bytes_safe(meta["@microsoft.graph.downloadUrl"], bearer_token=None)
    return download_bytes_safe(f"{meta_url}/content", bearer_token=token)


def get_embed_preview_url(drive_item_id: str, drive_id: str | None = None, user_token: str | None = None) -> dict[str, Any]:
    """POST /drives/{drive-id}/items/{item-id}/preview returning an authenticated SharePoint preview iframe URL."""
    cfg = get_config()
    d_id = drive_id or cfg.sharepoint_drive_id
    if not (cfg.microsoft_account_configured and d_id):
        return {
            "live": False,
            "endpoint": f"/drives/{d_id or 'kestrel-kr1'}/items/{drive_item_id}/preview",
        }
    token = user_token or get_app_access_token()
    url = f"https://graph.microsoft.com/v1.0/drives/{d_id}/items/{drive_item_id}/preview"
    _, res = http_json("POST", url, headers={"Authorization": f"Bearer {token}"}, body={})
    return {"live": True, **(res if isinstance(res, dict) else {})}


def poll_delta(drive_id: str | None = None, delta_token: str | None = None) -> dict[str, Any]:
    """Run Graph /delta query to incrementally sync modified SharePoint driveItems."""
    cfg = get_config()
    d_id = drive_id or cfg.sharepoint_drive_id
    if not (cfg.microsoft_account_configured and d_id):
        return {"ok": True, "mode": "local_seeded", "items": []}
    token = get_app_access_token()
    url = f"https://graph.microsoft.com/v1.0/drives/{d_id}/root/delta"
    if delta_token:
        url = delta_token if delta_token.startswith("http") else f"{url}?token={urllib.parse.quote(delta_token)}"
    _, res = http_json("GET", url, headers={"Authorization": f"Bearer {token}"})
    return {"ok": True, "mode": "microsoft_graph", "delta": res}


def handle_graph_webhook(query: dict[str, str], raw_body: bytes) -> tuple[int, str, Any]:
    """Handle Microsoft Graph webhook validationToken handshake and change notifications idempotently."""
    # Graph subscription creation requires echoing validationToken as text/plain HTTP 200 within 10s
    if "validationToken" in query:
        return 200, "text/plain", query["validationToken"]

    cfg = get_config()
    payload = json.loads(raw_body.decode("utf-8") or "{}")
    notifications = payload.get("value") or []
    results = []

    for note in notifications:
        client_state = str(note.get("clientState", ""))
        if cfg.microsoft_webhook_client_state and client_state != cfg.microsoft_webhook_client_state:
            raise PermissionError("Invalid Graph notification clientState")

        lifecycle = note.get("lifecycleEvent")
        if lifecycle:
            emit("index", f"Microsoft Graph subscription lifecycle event: {lifecycle}")
            results.append({"lifecycle": lifecycle, "action": "renew_queued"})
            continue

        resource = str(note.get("resource", "driveItem"))
        change_type = str(note.get("changeType", "updated"))
        ev_id = str(note.get("subscriptionId", "")) + ":" + resource + ":" + hashlib.sha256(raw_body).hexdigest()[:12]
        ev_hash = idempotency_key("graph_webhook", ev_id)
        is_new, prior = claim_event_idempotency(ev_hash, "sharepoint", change_type)
        if not is_new:
            results.append({"deduplicated": True, "resource": resource, "prior": prior})
            continue

        actor_id = "role_3d_cad"
        policy_gate.resolve_identity(actor_id)
        envelope = make_contract_envelope(
            source="sharepoint",
            actor_id=actor_id,
            project_scope="KESTREL-KR1",
            clearance_tier="general",
            resource_id=resource,
            approval_required=True,
            payload=note,
        )
        emit("index", f"SharePoint Graph notification ({change_type}): {resource}")
        append_audit(actor_id, "sharepoint", "graph_webhook", resource, "ALLOW", f"Processed Graph {change_type}")
        artifact = resource.split("/")[-1] if "/" in resource else "Housing_v4.step"
        if not artifact.lower().endswith((".step", ".stp")):
            critic = planner_harness.run_continuous_critic(actor_id=actor_id, trigger_type="eventbridge_cron", artifact_name=artifact)
        else:
            critic = planner_harness.run_continuous_critic(actor_id=actor_id, trigger_type="cad_upload", artifact_name=artifact)
        record_event_idempotency_result(ev_hash, {"resource": resource, "ok": True})
        results.append({"deduplicated": False, "envelope": envelope, "critic": critic})

    return 200, "application/json", {"ok": True, "processed": len(results), "results": results}
