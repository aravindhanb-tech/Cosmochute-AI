"""GitHub connector tests: fail-closed config, webhooks, idempotency, PR checks, RBAC.

The HTTP transport (`github_client._call`) is replaced with an in-memory recorder, so this
runs offline in GitHub Actions. It resets `state/`, so outside CI it requires --reset-ok.

    python eval/test_github_connector.py --reset-ok
"""

import hashlib
import hmac
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if not os.environ.get("CI") and "--reset-ok" not in sys.argv:
    sys.exit("Refusing to run: this test resets state/. Run in CI or pass --reset-ok.")

for k in ("GITHUB_TOKEN", "GITHUB_REPO", "GITHUB_REPOSITORY", "GITHUB_WEBHOOK_SECRET"):
    os.environ[k] = ""  # blank (not unset) so values from .env are not loaded
os.environ["DEV_MOCK_AUTH"] = "true"

from backend.connectors import github_checks, github_client  # noqa: E402
from backend.core import store  # noqa: E402
from backend.core.config import get_config  # noqa: E402

REPO = "example-org/example-repo"
CALLS: list[tuple[str, str, dict | None]] = []
ROUTES: dict[tuple[str, str], tuple[int, object]] = {}


def fake_call(method, path, body=None, params=None, retries=2):
    github_client._require()
    path = path.replace("{repo}", get_config().github_repo)
    CALLS.append((method, path, body))
    for (m, prefix), resp in ROUTES.items():
        if m == method and path.split("?")[0] == prefix:
            return resp
    return 404, {"message": "Not Found"}


def sign(secret: str, raw: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def main() -> None:
    store.reset()
    github_client._call = fake_call

    # --- Not configured: explicit, no fake data -------------------------------------------
    assert not github_client.configured()
    st = github_client.status()
    assert st["configured"] is False and set(st["missing"]) == {"GITHUB_TOKEN", "GITHUB_REPO"}
    pulls = github_client.list_pulls()
    assert pulls == {"configured": False, "repo": None, "error": "GITHUB_TOKEN is not set", "items": []}
    gi = github_client.create_sync_issue("CR-1", "t", "d")
    assert gi["ok"] is False and gi["mode"] == "not_configured"
    assert not CALLS, "no network calls when unconfigured"

    # Placeholder repo values are ignored; GITHUB_REPOSITORY (Actions) is the fallback.
    os.environ["GITHUB_REPO"] = "owner/repo"
    assert get_config().github_repo == ""
    os.environ["GITHUB_REPO"] = ""
    os.environ["GITHUB_REPOSITORY"] = REPO
    assert get_config().github_repo == REPO
    os.environ["GITHUB_TOKEN"] = "test-token-not-real"
    assert github_client.configured()

    # --- Reads are normalized from live API shapes -----------------------------------------
    ROUTES[("GET", f"/repos/{REPO}/pulls")] = (200, [{
        "number": 7, "title": "Raise limit REQ-123", "state": "open", "draft": False,
        "user": {"login": "dev-a"}, "head": {"ref": "feat/req-089", "sha": "a" * 40}, "base": {"ref": "main"},
        "body": "", "labels": [], "requested_reviewers": [], "html_url": f"https://github.com/{REPO}/pull/7",
    }])
    ROUTES[("GET", f"/repos/{REPO}/issues")] = (200, [
        {"number": 3, "title": "Real issue", "state": "open", "user": {"login": "dev-b"}, "labels": [], "assignees": []},
        {"number": 7, "title": "PR shadow", "pull_request": {}, "user": {"login": "dev-a"}},
    ])
    p = github_client.list_pulls()
    assert p["configured"] and p["repo"] == REPO and p["items"][0]["number"] == 7 and p["items"][0]["author"] == "dev-a"
    i = github_client.list_issues()
    assert [x["number"] for x in i["items"]] == [3], "PRs must be filtered out of issues"

    # API errors surface, never fall back to fake data.
    github_client._invalidate()
    ROUTES[("GET", f"/repos/{REPO}/pulls")] = (403, {"message": "Resource not accessible by personal access token"})
    p = github_client.list_pulls()
    assert p["items"] == [] and "403" in p["error"]

    # --- Identity: unknown principals are refused (GitHub itself enforces repository access) --
    try:
        github_client.api_get("someone-else", "/api/github/pulls", {})
        raise AssertionError("unknown identity must be denied GitHub access")
    except PermissionError:
        pass

    # --- Sync issue: idempotent, and a failed create can be retried ------------------------
    ROUTES[("POST", f"/repos/{REPO}/issues")] = (500, {"message": "boom"})
    r1 = github_client.create_sync_issue("CR-9", "Sync", "body")
    assert r1["ok"] is False
    ROUTES[("POST", f"/repos/{REPO}/issues")] = (201, {"number": 11, "title": "Sync", "html_url": "u", "user": {"login": "bot"}})
    r2 = github_client.create_sync_issue("CR-9", "Sync", "body")
    r3 = github_client.create_sync_issue("CR-9", "Sync", "body")
    assert r2["ok"] and not r2["deduplicated"] and r2["issue"]["number"] == 11
    assert r3["ok"] and r3["deduplicated"]
    assert sum(1 for m, pth, _ in CALLS if m == "POST" and pth.endswith("/issues")) == 2

    # --- PR checks against live PR data + commit status post-back --------------------------
    sha = "b" * 40
    ROUTES[("GET", f"/repos/{REPO}/pulls/8")] = (200, {
        "number": 8, "title": "Tune torque REQ-104", "body": "", "html_url": "pr8",
        "head": {"ref": "feat/torque", "sha": sha}, "base": {"ref": "main"},
    })
    ROUTES[("GET", f"/repos/{REPO}/pulls/8/files")] = (200, [{"filename": "config/torque.yaml", "status": "modified", "patch": "@@\n+f25: 6.5"}])
    import base64
    ROUTES[("GET", f"/repos/{REPO}/contents/config/torque.yaml")] = (200, {"encoding": "base64", "content": base64.b64encode(b"f25: 6.5\n").decode()})
    ROUTES[("GET", f"/repos/{REPO}/contents/.github/CODEOWNERS")] = (200, {"encoding": "base64", "content": base64.b64encode(b"/config/ @example-org/mech\n").decode()})
    ROUTES[("POST", f"/repos/{REPO}/statuses/{sha}")] = (201, {})
    res = github_client.run_pr_checks(8)
    assert res["state"] == "success", res
    status_body = next(b for m, pth, b in CALLS if m == "POST" and pth.endswith(f"/statuses/{sha}"))
    assert status_body["context"] == "cosmo/thread-check" and status_body["state"] == "success"

    # --- Webhooks: refused without a secret, refused with a bad signature, deduplicated ---
    raw = json.dumps({"action": "completed", "workflow_run": {"id": 99, "name": "CI", "run_number": 5,
                      "head_branch": "main", "conclusion": "failure", "html_url": "run99"}}).encode()
    hdrs = {"X-GitHub-Event": "workflow_run", "X-GitHub-Delivery": "del-1"}
    try:
        github_client.handle_webhook(hdrs, raw)
        raise AssertionError("must refuse when GITHUB_WEBHOOK_SECRET is unset")
    except PermissionError:
        pass
    os.environ["GITHUB_WEBHOOK_SECRET"] = "whsec-test"
    try:
        github_client.handle_webhook({**hdrs, "X-Hub-Signature-256": "sha256=deadbeef"}, raw)
        raise AssertionError("must refuse a bad signature")
    except PermissionError:
        pass
    good = {**hdrs, "X-Hub-Signature-256": sign("whsec-test", raw)}
    w1 = github_client.handle_webhook(good, raw)
    w2 = github_client.handle_webhook(good, raw)
    assert w1["deduplicated"] is False and w1["pipeline"]["conclusion"] == "failure"
    assert w2["deduplicated"] is True
    cards = store.load("teams_cards", [])
    assert any("GitHub Actions failed" in c["title"] for c in cards), "failed pipeline must notify"

    # --- Pure checks -------------------------------------------------------------------------
    rules = github_checks.parse_codeowners("# comment\n*.py @org/py\n/docs/ @org/docs\n")
    assert github_checks.owners_for(["a/b.py", "docs/x.md", "z.txt"], rules) == {"a/b.py": ["@org/py"], "docs/x.md": ["@org/docs"], "z.txt": []}
    leak = github_checks.run_checks("t REQ-001", "", "b", [{"filename": "x.py", "patch": "+token = ghp_" + "A" * 36}], {}, rules)
    assert not next(c for c in leak if c["name"] == "secret-scan")["ok"]

    print("GitHub connector tests: all passed")


if __name__ == "__main__":
    main()
