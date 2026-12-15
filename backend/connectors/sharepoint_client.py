"""Microsoft Graph change-notification endpoint (/webhooks/graph).

Reads of SharePoint, OneDrive and Teams live in m365_client and run under the signed-in user's
delegated token. This module only receives notifications; it holds no Graph token and makes no
Graph calls. Subscriptions are not created automatically in this read-only phase.
"""
import hashlib
import hmac
import json
from typing import Any

from backend.connectors.common import idempotency_key
from backend.core.config import get_config
from backend.core.dual_memory import record_live_event
from backend.core.store import append_audit, claim_event_idempotency, emit, record_event_idempotency_result

_ACTOR = "system:graph_webhook"


def handle_graph_webhook(query: dict[str, str], raw_body: bytes) -> tuple[int, str, Any]:
    """Validation handshake plus idempotent, clientState-verified change notifications (fail-closed)."""
    if "validationToken" in query:
        # Graph requires the token echoed as text/plain within 10 seconds when a subscription is created.
        return 200, "text/plain", query["validationToken"]

    expected = get_config().microsoft_webhook_client_state
    if not expected:
        raise PermissionError("Graph notifications refused: MICROSOFT_WEBHOOK_CLIENT_STATE is not set (fail-closed).")
    payload = json.loads(raw_body.decode("utf-8") or "{}")
    results = []
    for note in payload.get("value") or []:
        if not hmac.compare_digest(str(note.get("clientState", "")), expected):
            append_audit(_ACTOR, "sharepoint", "graph_webhook", "notification", "DENY", "clientState mismatch")
            raise PermissionError("Invalid Graph notification clientState")

        lifecycle = note.get("lifecycleEvent")
        if lifecycle:
            emit("index", f"Microsoft Graph subscription lifecycle event: {lifecycle}")
            results.append({"lifecycle": lifecycle})
            continue

        resource = str(note.get("resource", ""))
        change_type = str(note.get("changeType", "updated"))
        ev_id = f"{note.get('subscriptionId', '')}:{resource}:{hashlib.sha256(raw_body).hexdigest()[:12]}"
        ev_hash = idempotency_key("graph_webhook", ev_id)
        is_new, prior = claim_event_idempotency(ev_hash, "sharepoint", change_type)
        if not is_new:
            results.append({"deduplicated": True, "resource": resource, "prior": prior})
            continue
        record_live_event(ev_id, "microsoft_graph", change_type, resource, note, "received")
        emit("index", f"Microsoft Graph notification ({change_type}): {resource}")
        append_audit(_ACTOR, "sharepoint", "graph_webhook", resource, "ALLOW", f"Recorded Graph {change_type}")
        record_event_idempotency_result(ev_hash, {"resource": resource, "ok": True})
        results.append({"deduplicated": False, "resource": resource, "change_type": change_type})

    return 200, "application/json", {"ok": True, "processed": len(results), "results": results}
