"""Step Functions Task 4: Composite result.ok Joiner & Scrubbed Trace Extractor Lambda."""
from typing import Any

from backend.core import memorable_engine, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    ex = event.get("execution", {})
    trace_id = memorable_engine.record_verified_trace(
        role_space=event["policy"]["team_space"],
        intent=event.get("question", "stepfn_execution"),
        preconditions=["entra_role_verified", "policy_gate_passed"],
        steps=[{"tool": "stepfn.execute", "op": ex.get("mode", "checked_replay")}],
        postconditions=["result_ok_verified"],
        schema_hash="sha_stepfn_v1",
        result_ok=bool(ex.get("sources")) or ex.get("type") == "approvals",
        zero_llm_replay=bool(ex.get("zero_llm_replay", True)),
        tokens_used=int(ex.get("tokens_used", 0)),
        tool_calls=int(ex.get("tool_calls", 1)),
        latency_ms=float(ex.get("recall_ms", 0.0)),
    )
    return {**event, "trace_id": trace_id}
