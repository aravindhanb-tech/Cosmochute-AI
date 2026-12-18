"""`@GitHub HOW MANY REPOS ARE THERE?` runs the live GitHub repositories tool, never the document index.
Fake local GitHub API, synthetic repos (example owner). No network.
Run: python eval/test_github_scope.py"""

import json
import os
os.environ["COSMO_NATIVE_MODEL"] = "on"      # this file tests the retired model loop itself (opt-in)
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="gh-scope-"))
ACCOUNT = "tester@example.test"

USER_REPOS = [{"full_name": f"example-org/repo-{i:03d}", "name": f"repo-{i:03d}", "owner": {"login": "example-org"},
               "private": i % 3 == 0, "archived": False, "fork": False, "default_branch": "main", "language": "Python",
               "pushed_at": f"2026-12-{(i % 28) + 1:02d}T10:00:00Z", "html_url": f"https://github.example.test/example-org/repo-{i:03d}",
               "description": "synthetic"} for i in range(1, 131)]          # 130: forces a second page
ORG_EXTRA = [{**USER_REPOS[0]}, {**USER_REPOS[1], "full_name": "example-org/org-only", "name": "org-only",
                                 "html_url": "https://github.example.test/example-org/org-only"}]
STATE = {"token_ok": True, "calls": []}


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
        STATE["calls"].append(u.path)
        if not STATE["token_ok"] or self.headers.get("Authorization") != "Bearer gh-test-token":
            return self._send(401, {"message": "Bad credentials"})
        page, per = int(parse_qs(u.query).get("page", ["1"])[0]), int(parse_qs(u.query).get("per_page", ["30"])[0])
        if u.path == "/repos/example-org/repo-001":
            return self._send(200, {**USER_REPOS[0], "permissions": {"pull": True, "push": False}})
        rows = {"/user/repos": USER_REPOS, "/orgs/example-org/repos": ORG_EXTRA}.get(u.path)
        if rows is None:
            return self._send(404, {"message": "Not Found"})
        self._send(200, rows[(page - 1) * per: page * per])


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "gh-scope", "MICROSOFT_ALLOWED_ACCOUNTS": ACCOUNT,
                   "GITHUB_TOKEN": "gh-test-token", "GITHUB_REPO": "example-org/repo-001",
                   "GITHUB_API_URL": f"http://127.0.0.1:{srv.server_port}", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MODEL_ENDPOINT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "AWS_BEARER_TOKEN_BEDROCK": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "gh.db"
from backend.core import config  # noqa: E402

if hasattr(config.get_config, "cache_clear"):
    config.get_config.cache_clear()
store.users = lambda: [{"user_id": "me", "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                        "is_primary_role": True}]

from backend.aios import agent, gate, identity, untrusted  # noqa: E402
from backend.aios.cosmo_native import policy  # noqa: E402
from backend.core import planner_harness  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


PR = identity.principal_from_claims("me", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn=ACCOUNT, groups=[], profile={},
                                      extra_ids=("github:example-org/repo-001",))
gate.identity.resolve_principal = lambda actor: PR
Q = "@GitHub HOW MANY REPOS ARE THERE?"

scope, clean = planner_harness._resolve_tool_scope(Q, "all")
check("@GitHub sets the GitHub scope", scope == "github" and clean == "HOW MANY REPOS ARE THERE?")
usable = ["index.answer", "sharepoint.brief", "github.list_prs", "github.list_issues", "github.list_repos", "github.diagnose"]
d = policy.decide(clean, None, usable, scope)
check("the model/planner picks the live repositories tool", [t for t, _ in d["calls"]] == ["github.list_repos"])
check("planner: repository questions map to github.list_repos",
      [s.tool for s in agent.plan("how many repositories do we have", "all")[0]] == ["github.list_repos"])
check("planner: PR questions are not swallowed by the repo rule",
      "github.list_repos" not in [s.tool for s in agent.plan("open pull requests in the repo", "all")[0]])

out = gate.invoke("me", "github.list_repos", {}, provenance=untrusted.USER_INTENT, principal=PR)
r = out.get("result") or {}
check("tool pages through every repo and adds org-only ones (131, deduplicated)", out["status"] == "ok" and r.get("total") == 131)
priv = gate.invoke("me", "github.list_repos", {"visibility": "private"}, provenance=untrusted.USER_INTENT, principal=PR)["result"]
check("visibility filter", priv["total"] == sum(1 for x in USER_REPOS if x["private"]) and priv["all_total"] == 131)

res = agent.run_model("me", clean, PR, scope=scope)
ans = res.get("answer") or ""
steps = [s.get("tool") for s in (res.get("agent_trace") or {}).get("steps") or []]
check("full loop: answers with the live count", "131 GitHub repositories" in ans)
check("full loop: never touches the document index", "index.answer" not in steps and res.get("route") != "documents")
check("full loop: no document Sources and no 'Documents' label",
      not res.get("source_cards") and "Documents" not in json.dumps(res.get("tool_steps") or [], default=str)
      and "released document" not in ans)

vague = agent.run_model("me", "what is going on with the code base overall?", PR, scope="github")
check("@GitHub question with nothing to fetch still stays out of the documents",
      "index.answer" not in [s.get("tool") for s in (vague.get("agent_trace") or {}).get("steps") or []]
      and "couldn't find a released document" not in (vague.get("answer") or ""))

STATE["token_ok"] = False
from backend.connectors import github_client  # noqa: E402

github_client._invalidate()
bad = gate.invoke("me", "github.list_repos", {}, provenance=untrusted.USER_INTENT, principal=PR)
check("bad token: a clear GitHub auth diagnostic, not 'no document'",
      bad["status"] == "skipped" and "401" in bad["skipped"] and "token" in bad["skipped"])

srv.shutdown()
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
