"""Run the platform benchmark against this workspace's recorded activity (no demo data).

Fails only on what must always hold: the audit chain verifies and the identity gate refuses
unknown principals and AI sign-offs. Token and replay figures are reported, not asserted,
because they depend on how the assistant has actually been used.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core import benchmarks, store  # noqa: E402


def main() -> None:
    store.ensure_initialized()
    res = benchmarks.run_all_benchmarks()
    print(json.dumps(res, indent=2))
    assert res["rbac_exposure_count"] == 0, "identity gate probes failed"
    assert res["audit_chain_verified"] is True, "SHA-256 audit ledger does not verify"
    (ROOT / "eval" / "results_benchmarks.md").write_text(
        "# Platform benchmark\n\n```json\n" + json.dumps(res, indent=2) + "\n```\n", "utf-8"
    )
    print("\nPlatform benchmark passed.")


if __name__ == "__main__":
    main()
