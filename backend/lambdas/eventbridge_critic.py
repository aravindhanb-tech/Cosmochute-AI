"""AWS EventBridge Cron & SharePoint/WayPoint Webhook Lambda Handler."""
from typing import Any

from backend.core import planner_harness, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    detail = event.get("detail") or {}
    trigger_type = detail.get("trigger_type", "eventbridge_cron")
    actor_id = detail.get("actor_id", "role_3d_cad")
    artifact = detail.get("artifact", "Housing_v4.step")
    return planner_harness.run_continuous_critic(
        actor_id=actor_id,
        trigger_type=trigger_type,
        artifact_name=artifact,
        step_content=detail.get("step_content"),
    )
