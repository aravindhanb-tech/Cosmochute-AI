"""Step Functions Task 2: <60 ms Cascading Recall & Chained Graph Assembly Lambda."""
from typing import Any

from backend.core import memorable_engine, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    groups = tuple(event["policy"]["groups"])
    recall = memorable_engine.cascade_recall(event.get("question", ""), groups)
    return {
        **event,
        "recall": {
            "tier_hit": recall.tier_hit,
            "recall_ms": recall.recall_ms,
            "replay_ready": recall.replay_ready,
            "pointer_prompt": recall.pointer_prompt,
            "pointer_tokens": recall.pointer_tokens,
            "chained_plan": recall.chained_plan,
            "missing_steps": recall.missing_steps,
        },
    }
