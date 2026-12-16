from typing import Any

from backend.core import planner_harness, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    detail = event.get("detail") or {}
    trigger_type = detail.get("trigger_type", "eventbridge_cron")
    actor_id = detail.get("actor_id") or store.primary_role_id()
    artifact = detail.get("artifact", "")
    if detail.get("check") == "digital_thread":   # scheduled ontology impact check + procedure expiry
        from backend.aios import ontology

        return ontology.background_check()
    return planner_harness.run_continuous_critic(
        actor_id=actor_id,
        trigger_type=trigger_type,
        artifact_name=artifact,
        step_content=detail.get("step_content"),
    )
