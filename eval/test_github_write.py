"""GitHub issues and pull-request reviews, end to end through the chat and the two-step approval:
create an issue, read it, close it with a comment, comment, approve / request changes on a PR, read its reviews,
and the failure cases (own PR, missing token permission 403, not found 404, rejected 422, target changed after review).
A stateful fake GitHub API on 127.0.0.1 with synthetic example.test data; throw-away database; nothing real is touched.
Run: python eval/test_github_write.py"""

import json
import os
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="gh-write-"))
ME, OTHER = "tester-gh", "reviewer-two"
REPO, RO = "example-org/repo-001", "example-org/readonly"
NOW = "2026-12-16T10:00:00Z"
ISSUES = {REPO: {}, RO: {}}
COMMENTS: dict = {}
REVIEWS: dict = {}
PULLS = {7: {"author": OTHER, "head": "a1b2c3d4e5f6a7b8", "title": "Add wheel encoder filter"},
         8: {"author": ME, "head": "0f9e8d7c6b5a4321", "title": "My own change"}}
WRITES = []


def issue(repo, n, title, author, body="", state="open", reason=None, labels=(), assignees=()):
    return {"number": n, "title": title, "state": state, "state_reason": reason, "user": {"login": author}, "body": body,
            "labels": [{"name": x} for x in labels], "assignees": [{"login": x} for x in assignees], "locked": False,
            "comments": len(COMMENTS.get((repo, n), [])), "created_at": NOW, "updated_at": NOW, "closed_at": None,
            "html_url": f"https://github.example.test/{repo}/issues/{n}"}


ISSUES[REPO][5] = issue(REPO, 5, "Encoder drops packets", OTHER)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, headers=None):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _auth(self):
        if self.headers.get("Authorization") != "Bearer gh-test-token":
            self._send(401, {"message": "Bad credentials"})
            return False
        return True

    def _parts(self):
        p = urlparse(self.path).path.strip("/").split("/")
        return p

    def do_GET(self):
        if not self._auth():
            return
        p = self._parts()
        if p == ["user"]:
            return self._send(200, {"login": ME})
        if p == ["user", "repos"] or p[:1] == ["installation"]:
            return self._send(200, [{"name": "repo-001", "full_name": REPO, "private": False}])
        if len(p) >= 3 and p[0] == "repos":
            repo = f"{p[1]}/{p[2]}"
            rest = p[3:]
            if repo not in ISSUES:
                return self._send(404, {"message": "Not Found"})
            if not rest:
                push = repo == REPO
                return self._send(200, {"full_name": repo, "has_issues": True, "archived": False, "private": False,
                                        "default_branch": "main", "permissions": {"pull": True, "triage": push, "push": push}})
            if rest[0] == "issues" and len(rest) == 1:
                return self._send(200, [i for i in ISSUES[repo].values() if i["state"] == "open"])
            if rest[0] == "issues" and len(rest) >= 2:
                n = int(rest[1])
                if n in PULLS and len(rest) == 2:
                    pr = PULLS[n]
                    return self._send(200, {**issue(repo, n, pr["title"], pr["author"]), "pull_request": {"url": "x"}})
                if n not in ISSUES[repo]:
                    return self._send(404, {"message": "Not Found"})
                if len(rest) == 3 and rest[2] == "comments":
                    return self._send(200, COMMENTS.get((repo, n), []))
                return self._send(200, {**ISSUES[repo][n], "comments": len(COMMENTS.get((repo, n), []))})
            if rest[0] == "pulls" and len(rest) >= 2:
                n = int(rest[1])
                if n not in PULLS:
                    return self._send(404, {"message": "Not Found"})
                pr = PULLS[n]
                if len(rest) == 2:
                    return self._send(200, {"number": n, "title": pr["title"], "state": "open", "merged": False, "draft": False,
                                            "user": {"login": pr["author"]}, "head": {"sha": pr["head"], "ref": "feature"},
                                            "base": {"ref": "main"}, "html_url": f"https://github.example.test/{repo}/pull/{n}"})
                if rest[2] == "files":
                    return self._send(200, [{"filename": "fw/encoder.c", "status": "modified", "additions": 12, "deletions": 3,
                                             "patch": "@@ -1 +1 @@\n-old\n+new"}])
                if rest[2] == "reviews":
                    return self._send(200, REVIEWS.get(n, []))
                if rest[2] == "requested_reviewers":
                    return self._send(200, {"users": [{"login": "third-reviewer"}], "teams": []})
        return self._send(404, {"message": "Not Found"})

    def do_POST(self):
        if not self._auth():
            return
        p, body = self._parts(), self._body()
        repo, rest = f"{p[1]}/{p[2]}", p[3:]
        WRITES.append(("POST", repo, "/".join(rest), body))
        if repo == RO:
            return self._send(403, {"message": "Resource not accessible by personal access token",
                                    "documentation_url": "https://docs.github.com/rest"}, {"X-Accepted-GitHub-Permissions": "issues=write"})
        if rest == ["issues"]:
            n = max([0] + list(ISSUES[repo]) + list(PULLS)) + 1
            ISSUES[repo][n] = issue(repo, n, body["title"], ME, body.get("body", ""), labels=body.get("labels", ()),
                                    assignees=body.get("assignees", ()))
            return self._send(201, ISSUES[repo][n])
        if rest[0] == "issues" and rest[2] == "comments":
            n = int(rest[1])
            c = {"user": {"login": ME}, "body": body["body"], "created_at": NOW, "html_url": f"https://github.example.test/c/{n}"}
            COMMENTS.setdefault((repo, n), []).append(c)
            return self._send(201, c)
        if rest[0] == "pulls" and rest[2] == "reviews":
            n = int(rest[1])
            state = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED", "COMMENT": "COMMENTED"}[body["event"]]
            rv = {"user": {"login": ME}, "state": state, "body": body.get("body", ""), "submitted_at": NOW,
                  "commit_id": body.get("commit_id"), "html_url": f"https://github.example.test/r/{n}"}
            REVIEWS.setdefault(n, []).append(rv)
            return self._send(200, rv)
        return self._send(404, {"message": "Not Found"})

    def do_PATCH(self):
        if not self._auth():
            return
        p, body = self._parts(), self._body()
        repo, n = f"{p[1]}/{p[2]}", int(p[4])
        WRITES.append(("PATCH", repo, f"issues/{n}", body))
        if "ghost-user" in (body.get("assignees") or []):
            return self._send(422, {"message": "Validation Failed", "errors": [{"message": "ghost-user is not a valid assignee"}]})
        i = ISSUES[repo][n]
        for k in ("title", "body", "state", "state_reason"):
            if k in body:
                i[k] = body[k]
        if "labels" in body:
            i["labels"] = [{"name": x} for x in body["labels"]]
        if "assignees" in body:
            i["assignees"] = [{"login": x} for x in body["assignees"]]
        return self._send(200, i)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "gh-write", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test",
                   "GITHUB_TOKEN": "gh-test-token", "GITHUB_REPO": REPO, "GITHUB_API_URL": f"http://127.0.0.1:{srv.server_port}",
                   "LOCAL_MODEL_ENDPOINT": "", "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_PROVIDER": "none", "COSMO_MODEL_NAME": "",
                   "GITLAB_TOKEN": "", "GITLAB_PROJECT": "", "CLOUD_BEDROCK_ENABLED": "false", "COSMO_MEMORY_MODE": "off"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "ghw.db"

from backend.aios import agent, gate, identity, router  # noqa: E402
from backend.aios.cosmo_native import policy  # noqa: E402
from backend.connectors import ms_oauth, waypoint_session  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR = "me"
PR = identity.principal_from_claims(ACTOR, oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[],
                                    profile={}, extra_ids=(f"github:{REPO}",))
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
ms_oauth.is_connected = lambda a: False
waypoint_session.connected = lambda a: False
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(msg, sid="gh", scope="all"):
    r = router.handle({"user": ACTOR, "message": msg, "tool_scope": scope, "session_id": sid}, present, legacy)
    return r, [s["tool"] for s in (r.get("agent_trace") or {}).get("steps") or []]


def approval(r):
    return ((r.get("os_action") or {}).get("approval") or {})


def approve(r):
    a = approval(r)
    shown = gate.inspect(ACTOR, a["approval_id"])
    return shown, gate.approve_and_commit(ACTOR, a["approval_id"], shown["idem_key"], shown["diff_hash"])


def no_jargon(r):
    return "gate" not in (r.get("answer") or "").lower() and not r.get("sources")


# ---------------------------------------------------------------- create an issue
n0 = len(WRITES)
r, tools = chat("@GitHub create an issue titled Login times out with the body Users are signed out after five minutes")
a = approval(r)
check("create: routed to the GitHub issue tool (not documents)", tools == ["github.create_issue"] and r.get("route") != "documents")
check("create: staged for approval, nothing sent to GitHub yet", a.get("status") == "staged" and len(WRITES) == n0
      and "Nothing is sent until you approve" in r["answer"] and no_jargon(r))
try:
    gate.approve_and_commit(ACTOR, a["approval_id"], a["idem_key"], "x")
    check("create: approving without reviewing first is refused", False)
except Exception as e:
    check("create: approving without reviewing first is refused", "Review the changes first" in str(e) and len(WRITES) == n0)
shown, done = approve(r)
new_n = done["result"]["issue"]["number"]
check("create: the review shows the exact issue", "+ title: Login times out" in shown["diff"] and "five minutes" in shown["diff"])
check("create: created once on GitHub after approval", len(WRITES) == n0 + 1 and ISSUES[REPO][new_n]["title"] == "Login times out"
      and done["status"] == "committed")
again = gate.approve_and_commit(ACTOR, a["approval_id"], shown["idem_key"], shown["diff_hash"])
check("create: approving twice doesn't create a second issue", again.get("deduplicated") and len(WRITES) == n0 + 1)

# ---------------------------------------------------------------- read it, then close it with a comment (follow-up)
r, tools = chat(f"show issue #{new_n}", sid="gh2", scope="github")
check("read: issue read live", tools == ["github.issue"] and "Login times out" in r["answer"] and "open" in r["answer"])
r, tools = chat("close it saying fixed in the next release", sid="gh2", scope="github")
check("close: follow-up 'it' resolves to the issue just read", tools == ["github.update_issue"]
      and (r["agent_trace"]["steps"][0]["args"] or {}).get("number") == new_n)
shown, done = approve(r)
check("close: review shows the state change and the comment", "+ state: closed" in shown["diff"] and "+ comment: fixed in the next release" in shown["diff"])
check("close: closed as completed with the comment on GitHub", ISSUES[REPO][new_n]["state"] == "closed"
      and ISSUES[REPO][new_n]["state_reason"] == "completed" and COMMENTS[(REPO, new_n)][-1]["body"] == "fixed in the next release")
r, tools = chat(f"close issue #{new_n}", sid="gh3", scope="github")
check("close: closing an already-closed issue is refused with the reason", "already closed" in r["answer"])

# ---------------------------------------------------------------- comment / edit
r, tools = chat("comment on issue #5 saying looking into the encoder timing now", sid="gh4", scope="github")
shown, done = approve(r)
check("comment: staged, reviewed, posted", tools == ["github.comment"] and COMMENTS[(REPO, 5)][-1]["body"] == "looking into the encoder timing now")
r, tools = chat("add label bug to issue #5", sid="gh5", scope="github")
shown, done = approve(r)
check("labels: label added after approval", [x["name"] for x in ISSUES[REPO][5]["labels"]] == ["bug"] and "+ labels: bug" in shown["diff"])

# ---------------------------------------------------------------- PR reviews
r, tools = chat("review PR #7 and approve it", sid="gh6", scope="github")
shown, done = approve(r)
check("review: approve PR staged with the files, then submitted", tools == ["github.review_pr"] and "fw/encoder.c" in shown["diff"]
      and REVIEWS[7][-1]["state"] == "APPROVED")
check("review: pinned to the commit that was reviewed", REVIEWS[7][-1]["commit_id"] == PULLS[7]["head"])
r, tools = chat("request changes on PR #7 because the filter needs a unit test", sid="gh7", scope="github")
shown, done = approve(r)
check("review: request changes with the reason", REVIEWS[7][-1]["state"] == "CHANGES_REQUESTED"
      and REVIEWS[7][-1]["body"] == "the filter needs a unit test")
r, tools = chat("what reviews does PR #7 have?", sid="gh8", scope="github")
check("reviews: read back live, with who is still asked", tools == ["github.pr_reviews"] and "requested changes" in r["answer"]
      and "third-reviewer" in r["answer"])
n1 = len(WRITES)
r, tools = chat("approve PR #8", sid="gh9", scope="github")
check("review: approving your own PR is refused before anything is sent", "your own pull request" in r["answer"] and len(WRITES) == n1)

# ---------------------------------------------------------------- errors are reported, never faked
r, tools = chat(f"create an issue titled Needs access in {RO}", sid="gh10", scope="github")
a = approval(r)
shown = gate.inspect(ACTOR, a["approval_id"])
try:
    gate.approve_and_commit(ACTOR, a["approval_id"], shown["idem_key"], shown["diff_hash"])
    check("403: missing token permission is reported", False)
except Exception as e:
    msg = str(e)
    check("403: missing token permission is reported (status, permission, GitHub's reason)", "HTTP 403" in msg
          and "Issues: Read and write" in msg and "issues=write" in msg and "personal access token" in msg)
check("403: nothing marked as done", gate._row(a["approval_id"])["status"] == "failed" and not ISSUES[RO])
r, tools = chat("show issue #999", sid="gh11", scope="github")
check("404: a missing issue is reported with the status", "HTTP 404" in r["answer"] and "doesn't exist" in r["answer"])
r, tools = chat("assign issue #5 to ghost-user", sid="gh12", scope="github")
a = approval(r)
shown = gate.inspect(ACTOR, a["approval_id"])
try:
    gate.approve_and_commit(ACTOR, a["approval_id"], shown["idem_key"], shown["diff_hash"])
    check("422: GitHub's validation error is reported", False)
except Exception as e:
    check("422: GitHub's validation error is reported", "HTTP 422" in str(e) and "not a valid assignee" in str(e))
r, tools = chat("reopen issue #5 saying still happening", sid="gh13", scope="github")
ISSUES[REPO][5]["state"] = "closed"            # someone else changes it between review and approval
shown_ok = True
try:
    approve(r)
    shown_ok = False
except Exception as e:
    check("changed after review: approval refused, nothing sent", "changed" in str(e) or "can't go ahead" in str(e))
if not shown_ok:
    check("changed after review: approval refused, nothing sent", False)

# ---------------------------------------------------------------- routing and provenance
d = policy.decide("@GitHub close issue #5", None, ["github.update_issue", "index.answer", "github.list_issues"], "github")
check("model path: GitHub write intent goes to the GitHub tool", d["calls"] and d["calls"][0][0] == "github.update_issue")
check("provenance: a write is only staged from the user's own words", agent.user_asked_for("github.review_pr", "approve PR #7")
      and not agent.user_asked_for("github.review_pr", "show PR #7") and not agent.user_asked_for("github.create_issue", "list issues"))
src = (ROOT / "backend/aios/github_write.py").read_text("utf-8")
check("code: no hardcoded repositories, users or tokens", "example-org" not in src and "ghp_" not in src and "tester" not in src)

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
srv.shutdown()
sys.exit(1 if FAIL else 0)
