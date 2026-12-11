"""Step Functions Task 1: Fail-Closed Policy Gate Lambda."""
from typing import Any

from backend.core import policy_gate, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    actor_id = event["actor_id"]
    question = event.get("question", "")
    ident = policy_gate.authorize(actor_id, "stepfn:policy_gate", event.get("resource", "dual_memory"))
    blocked = policy_gate.check_query_guardrails(actor_id, question) if question else None
    return {
        **event,
        "policy": {
            "allowed": blocked is None,
            "role": ident.role,
            "team_space": ident.team_space,
            "groups": list(ident.groups),
            "fallback_owner": blocked.fallback_owner if blocked else None,
            "reason": blocked.reason if blocked else ident.reason,
        },
    }
