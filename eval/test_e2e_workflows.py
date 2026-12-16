"""Platform end-to-end test with no demo data, roles or sample files.

Covers the signed-in principal, the identity gate, the AI sign-off boundary, token binding,
chat threads, the CAD check refusing to guess, the audit chain and the benchmark run.
Resets local state, so it only runs in CI or with --reset-ok.
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if not (os.environ.get("CI") or "--reset-ok" in sys.argv):
    print("Refusing to run: this test resets local state. Run in CI or pass --reset-ok.")
    sys.exit(2)

from backend.core import auth, auth_policy, benchmarks, chats, planner_harness, policy_gate, store  # noqa: E402


def main() -> None:
    store.reset()
    store.ensure_initialized()

    # One principal, no Cosmo roles and no demo people or addresses.
    users = store.users()
    assert len(users) == 1 and users[0]["is_primary_role"], "exactly one signed-in principal"
    me = store.primary_role_id()
    raw = (ROOT / "data" / "users.json").read_text("utf-8").lower()
    for word in ("anika", "rahul", "vikram", "@demo", "intern", "ceo", "system 3"):
        assert word not in raw, f"demo identity '{word}' still in data/users.json"

    # Identity gate fails closed; AI agents can never sign off.
    try:
        policy_gate.resolve_identity("someone-else")
        raise AssertionError("unknown identity accepted")
    except PermissionError:
        pass
    try:
        policy_gate.enforce_human_approver("agent_planner", "Final sign-off", [])
        raise AssertionError("AI sign-off accepted")
    except PermissionError:
        pass
    policy_gate.enforce_human_approver(me, "Final sign-off", [])

    # A session token decides who you are; a request can't claim another identity.
    token = auth.issue_token({**store.user(me), "user_id": me})
    assert auth_policy.resolve_actor_from_request({"Authorization": f"Bearer {token}"}, explicit_actor="someone-else") == me

    # Chat threads: create, rename, pin, delete.
    c = chats.create_session(me, "Test thread", [{"who": "me", "text": "hello"}])
    c = chats.update_session(me, c["session_id"], title="Renamed thread", pinned=True)
    assert any(x["session_id"] == c["session_id"] and x["pinned"] for x in chats.list_sessions(me))
    chats.delete_session(me, c["session_id"])
    assert not any(x["session_id"] == c["session_id"] for x in chats.list_sessions(me))

    # The CAD check never fills in example numbers: without a real file it refuses and stages nothing.
    try:
        planner_harness.run_continuous_critic(me, "cad_upload", "")
        raise AssertionError("CAD check ran without a file")
    except ValueError:
        pass
    partial = planner_harness.run_continuous_critic(me, "cad_upload", "part.step", "ISO-10303-21;\nHEADER;\nENDSEC;\n")
    assert partial["ok"] is False and partial["staged_cr"] is None and partial["missing"], "incomplete file must not stage a CR"

    # Audit chain and the live benchmark.
    ok, n = store.verify_audit_chain()
    assert ok and n > 0, "audit chain must verify"
    bm = benchmarks.run_all_benchmarks()
    assert bm["audit_chain_verified"] and bm["rbac_exposure_count"] == 0, "benchmark gate probes must pass"

    store.reset()
    print(json.dumps({"e2e": "ALL_PASSED", "benchmark": {k: bm[k] for k in ("zero_llm_replay_pct", "rbac_exposure_count", "audit_chain_verified")}}, indent=2))


if __name__ == "__main__":
    main()
