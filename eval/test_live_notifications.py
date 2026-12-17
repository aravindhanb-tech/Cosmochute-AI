"""Live notifications from real sources only (no sample data), each app's connection state reported, and a newly
raised GitHub issue read back live through both the notifications feed and the assistant. Fake GitHub API on
127.0.0.1 with synthetic example.test data; throw-away database.
Run: python eval/test_live_notifications.py"""

import datetime as dt
import hashlib
import hmac
import json
import os
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="live-notify-"))
ME = "tester-gh"
NOW = lambda: dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
OLD = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
GH = {"account": [], "repo": [], "runs": [], "calls": []}


def issue(n, title, author, repo, created=None, updated=None, state="open"):
    created = created or NOW()
    return {"id": n, "number": n, "title": title, "state": state, "user": {"login": author}, "body": "", "labels": [], "assignees": [],
            "comments": 0, "created_at": created, "updated_at": updated or created, "repository": {"full_name": repo},
            "html_url": f"https://github.example.test/{repo}/issues/{n}", "url": f"https://api.github.example.test/repos/{repo}/issues/{n}"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        GH["calls"].append((u.path, q))
        if self.headers.get("Authorization") != "Bearer gh-test-token":
            return self._send(401, {"message": "Bad credentials"})
        since = q.get("since", "")
        if u.path == "/user":
            return self._send(200, {"login": ME})
        if u.path == "/issues":
            rows = [i for i in GH["account"] if i["updated_at"] >= since]
            if q.get("filter") == "created":
                rows = [i for i in rows if i["user"]["login"] == ME]
            return self._send(200, rows)
        if u.path == "/repos/example-org/repo-001/issues":
            rows = [i for i in GH["repo"] if i["updated_at"] >= since and (q.get("state") == "all" or i["state"] == q.get("state", "open"))]
            return self._send(200, rows)
        if u.path == "/repos/example-org/repo-001/pulls":
            return self._send(200, [])
        if u.path == "/repos/example-org/repo-001/actions/runs":
            return self._send(200, {"workflow_runs": GH["runs"], "total_count": len(GH["runs"])})
        if u.path == "/repos/example-org/repo-001":
            return self._send(200, {"full_name": "example-org/repo-001", "permissions": {"pull": True, "push": False}})
        return self._send(404, {"message": "Not Found"})


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "live-notify", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test",
                   "GITHUB_TOKEN": "gh-test-token", "GITHUB_REPO": "example-org/repo-001", "GITHUB_WEBHOOK_SECRET": "whsec-gh",
                   "GITHUB_API_URL": f"http://127.0.0.1:{srv.server_port}", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MODEL_ENDPOINT": "",
                   "COSMO_MODEL_PROVIDER": "none", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "GITLAB_PROJECT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "COSMO_MEMORY_MODE": "off"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "notify.db"

from backend.aios import agent, gate, identity, notifications, router, untrusted  # noqa: E402
from backend.aios.cosmo_native import policy  # noqa: E402
from backend.connectors import github_client, ms_oauth, waypoint_session  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR, OID = "me", str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[], profile={},
                                    extra_ids=("github:example-org/repo-001",))
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
ms_oauth.is_connected = lambda a: False
waypoint_session.connected = lambda a: False
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(msg, sid="conv-n"):
    return router.handle({"user": ACTOR, "message": msg, "tool_scope": "all", "session_id": sid}, present, legacy)


# ---------------------------------------------------------------- 1. nothing new: a real empty list + each app's state
GH["account"] = [issue(3, "Old closed thing", "someone", "example-org/other", created=OLD, updated=OLD, state="closed")]
feed = notifications.live_feed(ACTOR, refresh=True)
st = {x["label"]: x for x in feed["sources"]}
check("feed: no sample data when nothing is new", feed["items"] == [])
check("feed: each app's state is reported", st["GitHub issues"]["status"] == "checked" and st["Teams"]["status"] == "not_connected"
      and st["WayPoint"]["status"] == "not_connected" and "isn't" in st["Calendar"]["note"])
src = Path(ROOT, "backend/aios/notifications.py").read_text("utf-8") + Path(ROOT, "frontend/src/components/MissionControlApp.tsx").read_text("utf-8")
check("code: no mock/sample notification arrays", not any(w in src.lower() for w in ("mock_notif", "sample_notif", "demo_notif", "fake_notif")))

# ---------------------------------------------------------------- 2. I raise an issue in another repo -> seen at once
GH["account"].append(issue(41, "Wheel encoder drops packets", ME, "example-org/rover-fw"))
feed = notifications.live_feed(ACTOR, refresh=True)
it = next((i for i in feed["items"] if i["kind"] == "issue"), {})
check("feed: just-raised issue appears (another repo, raised by me)", it.get("title") == "Issue #41 Wheel encoder drops packets"
      and "You opened it" in it.get("detail", "") and "example-org/rover-fw" in it.get("detail", ""))
check("feed: issues read live, not from cache", any(p == "/issues" and q.get("since") for p, q in GH["calls"]))

steps = agent.plan("show the issue I just raised")[0]
check("route: 'the issue I just raised' -> live recent issues (mine)", [(s.tool, s.args) for s in steps]
      == [("github.list_issues", {"recent": True, "days": 1, "mine": True})])
d = policy.decide("any new notifications?", None, ["notifications.check", "index.answer"], "all")
check("route: Cosmo model path checks notifications live", d["calls"] == [("notifications.check", {})])

r = chat("show the issue I just raised")
check("assistant: reads back the newly raised issue", "#41" in r["answer"] and "Wheel encoder drops packets" in r["answer"]
      and "you opened it" in r["answer"])
check("assistant: live answer, no document Sources", not r.get("sources") and "gate" not in r["answer"].lower())

# ---------------------------------------------------------------- 3. I update it -> new notification, assistant sees the update
GH["account"][-1] = issue(41, "Wheel encoder drops packets at 2 kHz", ME, "example-org/rover-fw",
                          created=GH["account"][-1]["created_at"], updated=NOW(), state="open")
r = chat("any notifications?")
check("assistant: notifications answer lists the updated issue", "Wheel encoder drops packets at 2 kHz" in r["answer"]
      and "Checked:" in r["answer"] and "Not checked:" in r["answer"] and "isn't connected" in r["answer"])
r = chat("what github issues were updated recently?")
check("assistant: recent issues include the edit", "2 kHz" in r["answer"] and "Old closed thing" not in r["answer"])

# ---------------------------------------------------------------- 4. CI noise collapsed; webhook pushes the issue
GH["runs"] = [{"id": 9, "name": "CI", "head_branch": "dev", "conclusion": "failure", "status": "completed", "actor": {"login": ME},
               "updated_at": NOW(), "html_url": "https://github.example.test/r/9"},
              {"id": 8, "name": "CI", "head_branch": "dev", "conclusion": "failure", "status": "completed", "actor": {"login": ME},
               "updated_at": OLD, "html_url": "https://github.example.test/r/8"},
              {"id": 7, "name": "Lint", "head_branch": "dev", "conclusion": "success", "status": "completed", "actor": {"login": ME},
               "updated_at": NOW(), "html_url": "https://github.example.test/r/7"}]
github_client._invalidate()
feed = notifications.live_feed(ACTOR, refresh=True)
check("feed: one CI failure per workflow+branch (latest run only)", sum(1 for i in feed["items"] if i["title"] == "CI failed: CI") == 1)

body = json.dumps({"action": "opened", "issue": {"number": 42, "title": "Thermal sensor offline", "user": {"login": ME},
                                                  "assignees": [], "html_url": "https://github.example.test/example-org/rover-fw/issues/42",
                                                  "updated_at": NOW()},
                   "repository": {"full_name": "example-org/rover-fw"}, "sender": {"login": ME}}).encode()
sig = "sha256=" + hmac.new(b"whsec-gh", body, hashlib.sha256).hexdigest()
github_client.handle_webhook({"X-GitHub-Event": "issues", "X-GitHub-Delivery": str(uuid.uuid4()), "X-Hub-Signature-256": sig}, body)
feed = notifications.live_feed(ACTOR)                 # no refresh: the webhook cleared the cache itself
check("webhook: issue event pushed to its author and shown immediately",
      any(i["title"] == "Issue #42 Thermal sensor offline" and i["kind"] == "issue" for i in feed["items"]))

# ---------------------------------------------------------------- 5. credential failure: said clearly, never faked
os.environ["GITHUB_TOKEN"] = "wrong-token"
from backend.core import config  # noqa: E402

getattr(config, "get_config", lambda: None).cache_clear() if hasattr(getattr(config, "get_config", None), "cache_clear") else None
github_client._invalidate()
res = gate.invoke(ACTOR, "github.list_issues", {"recent": True, "days": 7}, provenance=untrusted.USER_INTENT, principal=PR)
check("auth: bad token -> clear diagnostic, no invented issues",
      res["status"] in ("skipped", "error") and ("401" in json.dumps(res) or "token" in json.dumps(res).lower()))

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
