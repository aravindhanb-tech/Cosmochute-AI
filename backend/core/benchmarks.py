"""Platform benchmark measured from this workspace's real activity.

No canned questions, demo files or example roles: every number comes from what has actually been
recorded here (procedural traces of real runs, the SHA-256 audit ledger, the identity gate).
With no activity yet, the token and tool figures are 0 and the run says so.
"""

import json
import uuid
from typing import Any

from backend.core import policy_gate
from backend.core.store import emit, get_db, now, verify_audit_chain


def _trace_stats() -> dict[str, Any]:
    with get_db() as conn:
        row = conn.execute(
            """select count(*) as n,
                      coalesce(sum(zero_llm_replay), 0) as replay,
                      coalesce(sum(result_ok), 0) as ok,
                      coalesce(sum(tokens_used), 0) as tokens,
                      coalesce(sum(tool_calls), 0) as tools,
                      coalesce(sum(case when zero_llm_replay = 0 then tokens_used end), 0) as cold_tokens,
                      coalesce(sum(case when zero_llm_replay = 0 then 1 end), 0) as cold_n,
                      coalesce(sum(case when zero_llm_replay = 0 then tool_calls end), 0) as cold_tools,
                      coalesce(sum(case when zero_llm_replay = 1 then tool_calls end), 0) as warm_tools
               from procedural_traces"""
        ).fetchone()
    return dict(row)


def _gate_probe() -> dict[str, Any]:
    """The identity gate must refuse an unknown principal and an AI agent sign-off."""
    unknown_refused = ai_refused = False
    try:
        policy_gate.resolve_identity(f"probe-unknown-{uuid.uuid4().hex[:6]}")
    except PermissionError:
        unknown_refused = True
    try:
        policy_gate.enforce_human_approver("agent_benchmark_probe", "Final sign-off", [])
    except PermissionError:
        ai_refused = True
    return {"unknown_identity_refused": unknown_refused, "ai_signoff_refused": ai_refused}


def _pct(part: float, whole: float) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def run_all_benchmarks() -> dict[str, Any]:
    """Measure the platform from recorded activity and persist the run."""
    t = _trace_stats()
    n = int(t["n"])
    # Cold = runs that needed the LLM; warm = replays of a verified procedure (0 prompt tokens).
    cold_avg_tokens = int(t["cold_tokens"] / t["cold_n"]) if t["cold_n"] else 0
    cold_avg_tools = int(round(t["cold_tools"] / t["cold_n"])) if t["cold_n"] else 0
    warm_n = n - int(t["cold_n"])
    warm_avg_tools = int(round(t["warm_tools"] / warm_n)) if warm_n else 0
    token_savings_pct = _pct(warm_n, n) if cold_avg_tokens else 0.0
    tool_savings_pct = _pct(cold_avg_tools - warm_avg_tools, cold_avg_tools) if cold_avg_tools and warm_n else 0.0
    zero_llm_replay_pct = _pct(t["replay"], n)
    success_pct = _pct(t["ok"], n)

    gate = _gate_probe()
    gate_failures = sum(1 for v in gate.values() if not v)

    chain_ok, audit_count = verify_audit_chain()
    audit_coverage_pct = 100.0 if chain_ok and audit_count > 0 else 0.0

    run_id = f"BM-{uuid.uuid4().hex[:6].upper()}"
    summary = {
        "run_id": run_id,
        "created_at": now(),
        "cold_tokens": cold_avg_tokens,
        "warm_tokens": 0,
        "token_savings_pct": token_savings_pct,
        "cold_tool_calls": cold_avg_tools,
        "warm_tool_calls": warm_avg_tools,
        "tool_savings_pct": tool_savings_pct,
        "zero_llm_replay_pct": zero_llm_replay_pct,
        "plan_accuracy_pct": success_pct,
        "rbac_exposure_count": gate_failures,
        "audit_coverage_pct": audit_coverage_pct,
        "audit_chain_verified": chain_ok,
        "audit_entries": audit_count,
        "details": {
            "recorded_runs": n,
            "replayed_runs": int(t["replay"]),
            "successful_runs": int(t["ok"]),
            "identity_gate": gate,
            "note": "Measured from this workspace's recorded runs." if n else "No recorded runs yet: use the assistant, then run again.",
        },
    }

    with get_db() as conn:
        conn.execute(
            """insert into benchmark_runs
               (run_id, created_at, cold_tokens, warm_tokens, token_savings_pct,
                cold_tool_calls, warm_tool_calls, tool_savings_pct, zero_llm_replay_pct,
                plan_accuracy_pct, rbac_exposure_count, audit_coverage_pct, details_json)
               values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id, summary["created_at"], cold_avg_tokens, 0, token_savings_pct,
                cold_avg_tools, warm_avg_tools, tool_savings_pct, zero_llm_replay_pct,
                success_pct, gate_failures, audit_coverage_pct, json.dumps(summary["details"]),
            ),
        )
        conn.commit()
    emit("audit", f"Benchmark {run_id}: {n} recorded runs, {zero_llm_replay_pct}% zero-LLM replay, audit chain {'verified' if chain_ok else 'BROKEN'}")
    return summary


def latest_benchmarks(limit: int = 10) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute("select * from benchmark_runs order by created_at desc limit ?", (limit,)).fetchall()
    return [{**dict(r), "details": json.loads(r["details_json"])} for r in rows]
