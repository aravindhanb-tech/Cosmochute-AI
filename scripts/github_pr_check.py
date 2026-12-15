"""Run Cosmo's deterministic PR checks against a live pull request and post `cosmo/thread-check`.

Used by .github/workflows/thread-check.yml. Inside GitHub Actions the repository comes from
GITHUB_REPOSITORY and the PR number from the event payload, so nothing is hard-coded.

    python scripts/github_pr_check.py            # PR number from $GITHUB_EVENT_PATH
    python scripts/github_pr_check.py --pr 12    # explicit PR number
    python scripts/github_pr_check.py --pr 12 --no-status   # dry run, no status post
"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.connectors import github_client  # noqa: E402


def _pr_from_event() -> int | None:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not Path(path).exists():
        return None
    event = json.loads(Path(path).read_text("utf-8"))
    number = (event.get("pull_request") or {}).get("number") or event.get("number")
    return int(number) if number else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pr", type=int, default=None)
    ap.add_argument("--no-status", action="store_true", help="do not post the commit status")
    args = ap.parse_args()

    number = args.pr or _pr_from_event()
    if not number:
        print("No pull request number (pass --pr or run on a pull_request event).", file=sys.stderr)
        return 2
    if not github_client.configured():
        print("GitHub is not configured: GITHUB_TOKEN and GITHUB_REPO/GITHUB_REPOSITORY are required.", file=sys.stderr)
        return 2

    res = github_client.run_pr_checks(number, post_status=not args.no_status)
    lines = [f"### cosmo/thread-check · PR #{number}: {res['state']}", "", "| Check | Result | Detail |", "|---|---|---|"]
    for c in res["checks"]:
        lines.append(f"| `{c['name']}` | {'pass' if c['ok'] else 'FAIL'} | {c['detail']} |")
    posted = res.get("status_posted")
    if posted is not None and not posted.get("ok"):
        lines += ["", f"Commit status could not be posted: {posted.get('error')}"]
    report = "\n".join(lines)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")
    return 0 if res["state"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
