"""Run the 4 Cloud Verification Benchmarks & Fail-Closed RBAC Audit on the Agentic OS."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core import benchmarks, planner_harness, store  # noqa: E402


def main() -> None:
    store.reset()
    # Exercise Housing_v4.step EventBridge drift detection -> CR-302 staging
    critic = planner_harness.run_continuous_critic("role_3d_cad", "cad_upload", "Housing_v4.step")
    assert critic["drift_detected"], "Expected mass/thermal drift on Housing_v4.step"
    assert critic["staged_cr"]["cr_id"] == "CR-302", "Expected CR-302 to be pre-staged"

    res = benchmarks.run_all_benchmarks()
    print(json.dumps(res, indent=2))
    assert res["token_savings_pct"] >= 90.0, "Expected >=90% token savings via <300-token pointers"
    assert res["tool_savings_pct"] >= 40.0, "Expected >=40% tool call savings"
    assert res["zero_llm_replay_pct"] == 100.0, "Expected 100% zero-LLM replay rate on routine checks"
    assert res["plan_accuracy_pct"] == 100.0, "Expected 100% continuous drift detection accuracy"
    assert res["rbac_exposure_count"] == 0, "Expected 0 RBAC unauthorized exposures"
    assert res["audit_chain_verified"] is True, "Expected valid SHA-256 immutable audit ledger"
    print("\nALL 4 AGENTIC OS BENCHMARKS PASSED!")


if __name__ == "__main__":
    main()
