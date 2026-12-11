"""Boeing-Pattern Centralized AWS Bedrock Gateway Lambda (Policy-Gated + Zero-Retention)."""
from typing import Any

from backend.core import bedrock_reasoner, policy_gate, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    actor_id = event["actor_id"]
    question = event["question"]
    ident = policy_gate.authorize(actor_id, "bedrock_gateway", event.get("resource", "inference"))
    blocked = policy_gate.check_query_guardrails(actor_id, question)
    if blocked:
        return {"allowed": False, "reason": blocked.reason, "fallback_owner": blocked.fallback_owner}
    sources = [(s["text"], s["cite"]) for s in event.get("sources", [])]
    return {
        "allowed": True,
        "role": ident.role,
        **bedrock_reasoner.synthesize_answer(
            question=question,
            sources=sources,
            pointer_prompt=event.get("pointer_prompt", ""),
            notes=event.get("notes", []),
            use_llm=True,
        ),
    }
