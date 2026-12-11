"""Step Functions Task 3: Zero-LLM Checked Replay or AWS Bedrock Planner Bridge Lambda."""
from typing import Any

from backend.core import planner_harness, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    use_llm = not event.get("recall", {}).get("replay_ready", False)
    result = planner_harness.run_ask_mode(event["actor_id"], event["question"], use_llm=use_llm)
    return {**event, "execution": result}
