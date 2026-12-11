"""SpaceX-Pattern Decoupled WayPoint Connector Lambda (Direct API + user_id/project RBAC)."""
from typing import Any

from backend.connectors import waypoint
from backend.core import policy_gate, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    actor_id = event["actor_id"]
    op = event.get("operation", "list")
    ident = policy_gate.authorize(actor_id, f"waypoint:{op}", event.get("cr_id", "milestones"))
    if op == "inspect":
        return waypoint.inspect_change_request(actor_id, event["cr_id"])
    if op == "decide":
        return waypoint.decide_change_request(actor_id, event["cr_id"], event["action"], event.get("comment", ""))
    return {
        "milestones": waypoint.list_milestones(ident.groups),
        "change_requests": waypoint.list_change_requests(ident.groups),
    }
