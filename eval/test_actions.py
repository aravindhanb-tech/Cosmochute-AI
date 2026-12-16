"""In-tool actions: preview -> confirm, GitHub-permission gates, single use, and safe write paths. No network."""

import base64
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

if not (os.environ.get("CI") or "--reset-ok" in sys.argv):
    print("Refusing to run: this test resets local state. Run in CI or pass --reset-ok.")
    sys.exit(2)

os.environ.update({"DEV_MOCK_AUTH": "true", "GITHUB_TOKEN": "test-token", "GITHUB_REPO": "acme/rocket",
                   "SESSION_SECRET": "test-secret-for-actions"})

from backend.connectors import github_actions, github_client as gh, ms_oauth  # noqa: E402
from backend.core import actions, config, store  # noqa: E402

config.get_config.cache_clear() if hasattr(config.get_config, "cache_clear") else None

CALLS: list[tuple[str, str, dict | None]] = []
STATE = {"checks_fail": True, "branches": {"main": "basesha"}, "perm": "push"}
_LEVELS = ("pull", "triage", "push", "maintain", "admin")


def fake_call(method, path, body=None, params=None, retries=2):
    path = path.replace("{repo}", "acme/rocket")
    CALLS.append((method, path, body))
    if method == "GET" and path == "/repos/acme/rocket":
        have = _LEVELS.index(STATE["perm"])
        return 200, {"permissions": {lvl: i <= have for i, lvl in enumerate(_LEVELS)}}
    if method == "GET" and path.endswith("/pulls/7"):
        return 200, {"number": 7, "title": "Fix thrust table", "state": "open", "draft": False, "mergeable": True,
                     "mergeable_state": "clean", "html_url": "u", "user": {"login": "dev"}, "body": "",
                     "head": {"sha": "headsha", "ref": "feature"}, "base": {"ref": "main"}, "labels": []}
    if path.endswith("/pulls/7/files"):
        return 200, [{"filename": "a.py", "status": "modified", "additions": 1, "deletions": 1}]
    if path.endswith("/check-runs"):
        return 200, {"check_runs": [{"name": "CI", "status": "completed",
                                     "conclusion": "failure" if STATE["checks_fail"] else "success", "html_url": "x"}]}
    if path.endswith("/commits/headsha/status"):
        return 200, {"statuses": []}
    if path.endswith("/pulls/7/reviews") and method == "GET":
        return 200, []
    if path.endswith("/pulls/7/merge"):
        return 200, {"merged": True, "sha": "m", "message": "ok"}
    if "/git/ref/heads/" in path:
        b = path.rsplit("/heads/", 1)[1]
        return (200, {"object": {"sha": STATE["branches"][b]}}) if b in STATE["branches"] else (404, {})
    if path.endswith("/git/refs") and method == "POST":
        STATE["branches"][body["ref"].rsplit("/", 1)[1]] = body["sha"]
        return 201, {}
    if "/contents/" in path and method == "GET":
        return 200, {"type": "file", "size": 10, "sha": "filesha", "content": base64.b64encode(b"old\n").decode()}
    if "/contents/" in path and method == "PUT":
        return 201, {}
    if path.endswith("/pulls") and method == "POST":
        return 201, {"number": 8, "html_url": "pr8"}
    if path.endswith("/issues/3/comments"):
        return 201, {"html_url": "c"}
    return 404, {"message": "not found"}


gh._call = fake_call
gh._get = lambda path, params=None, cache=True: fake_call("GET", path, params=params)[1]


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def main() -> None:
    store.ensure_initialized()
    me = eng = signer = store.primary_role_id()

    # Preview never writes; execute does, once.
    p = actions.preview(eng, "github.comment", {"number": 3, "body": "Looking into this"})
    check(p["confirm_token"] and not any(m != "GET" for m, _, _ in CALLS), "preview must not write")
    r = actions.execute(eng, p["confirm_token"])
    check(r["ok"] and not r["deduplicated"], "execute should run")
    check(actions.execute(eng, p["confirm_token"])["deduplicated"], "a confirmation is single use")

    # Tampered / foreign / expired confirmations are refused.
    b64, sig = p["confirm_token"].split(".", 1)
    claims = json.loads(base64.urlsafe_b64decode(b64))
    claims["p"]["body"] = "something else"
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode() + "." + sig
    for bad, who in ((forged, eng), (actions.preview(eng, "github.comment", {"number": 3, "body": "x"})["confirm_token"], "someone-else")):
        try:
            actions.execute(who, bad)
            raise AssertionError("tampered or foreign confirmation accepted")
        except PermissionError:
            pass
    expired = actions._sign({**claims, "p": {"number": 3, "body": "x"}, "exp": 1, "j": "old"})
    try:
        actions.execute(eng, expired)
        raise AssertionError("expired confirmation accepted")
    except PermissionError:
        pass

    # No Cosmo roles: an unknown identity is refused; otherwise GitHub's own permission decides.
    try:
        actions.preview("someone-else", "github.comment", {"number": 3, "body": "x"})
        raise AssertionError("unknown identity must be refused")
    except PermissionError:
        pass
    STATE["perm"] = "pull"  # read-only access in GitHub
    check(actions.preview(me, "github.comment", {"number": 3, "body": "x"})["confirm_token"], "read access can comment")
    for name, params in (("github.pr_merge", {"number": 7}), ("github.rerun", {"run_id": 1}),
                         ("github.issue_state", {"number": 3, "state": "closed"})):
        try:
            actions.preview(me, name, params)
            raise AssertionError(f"read-only GitHub access must not allow {name}")
        except PermissionError as e:
            check("GitHub" in str(e), "the refusal must name GitHub's permission")
    cat = actions.catalog(me)["actions"]
    check(cat["github.comment"]["allowed"] and not cat["github.pr_merge"]["allowed"], "catalog must follow GitHub permission")
    STATE["perm"] = "push"
    check(actions.catalog(me)["actions"]["github.pr_merge"]["allowed"], "write access unlocks merge")

    # Merge is blocked while checks fail, and pinned to the reviewed head commit when allowed.
    m = actions.preview(signer, "github.pr_merge", {"number": 7})
    check(m["blocked"] and not m["confirm_token"], "merge must be blocked with failing checks")
    STATE["checks_fail"] = False
    m = actions.preview(signer, "github.pr_merge", {"number": 7, "method": "squash"})
    check(m["confirm_token"] and not m["blocked"], "merge should be allowed when checks pass")
    actions.execute(signer, m["confirm_token"])
    merge_call = [c for c in CALLS if c[1].endswith("/pulls/7/merge")][-1]
    check(merge_call[2]["sha"] == "headsha", "merge must be pinned to the previewed head sha")

    # Fix PR: diff preview, new cosmo-fix/ branch, never writes to the base branch.
    f = actions.preview(eng, "github.fix_pr", {"branch": "evals", "base": "main", "title": "Fix evals",
                                               "edits": [{"path": "eval/x.py", "content": "new\n"}]})
    check(f["summary"][0][1] == "cosmo-fix/evals" and "-old" in f["diff"] and "+new" in f["diff"], "fix PR preview wrong")
    actions.execute(eng, f["confirm_token"])
    puts = [c for c in CALLS if c[0] == "PUT" and "/contents/" in c[1]]
    check(puts and all(c[2]["branch"] == "cosmo-fix/evals" for c in puts), "file commits must go to the fix branch only")
    for bad in ({"branch": "x", "base": "main", "title": "t", "edits": [{"path": "../etc/passwd", "content": "x"}]},
                {"branch": "a..b", "base": "main", "title": "t", "edits": [{"path": "a", "content": "x"}]}):
        try:
            actions.preview(eng, "github.fix_pr", bad)
            raise AssertionError("unsafe fix PR input accepted")
        except ValueError:
            pass

    # Microsoft writes: blocked without the scope, and only allow-listed write paths exist.
    t = actions.preview(eng, "teams.post_message", {"team_id": "t1", "channel_id": "c1", "text": "hello"})
    check(t["blocked"] and not t["confirm_token"], "Teams post must be blocked without a Microsoft session/scope")
    for method, path in (("POST", "/teams/t/channels/c/messages"), ("PUT", "/drives/d/items/p:/f.txt:/content")):
        ms_oauth._check_path(method, path, write=True)
        try:
            ms_oauth._check_path(method, path)
            raise AssertionError("writes must need write=True")
        except PermissionError:
            pass
    for method, path in (("POST", "/chats/x/messages"), ("DELETE", "/drives/d/items/i"), ("PATCH", "/me"),
                         ("POST", "/users/u/sendMail")):
        try:
            ms_oauth._check_path(method, path, write=True)
            raise AssertionError(f"{method} {path} must stay blocked")
        except PermissionError:
            pass

    audit = json.dumps(store.audit_entries(200))
    check("action:github.comment" in audit and "action:github.pr_merge" in audit, "actions must be audited")
    print("In-tool action tests: all passed")


if __name__ == "__main__":
    main()
