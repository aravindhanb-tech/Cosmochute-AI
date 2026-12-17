"""Phase 2 Code Mode: typed SDK stubs, an isolated V8 sandbox, and the host-side credential proxy.

  (a) one script cross-queries SharePoint and GitHub: condensed output and accurate Sources
  (b) the sandbox has no access to tokens or host environment secrets
  (c) a WRITE inside a script halts it cleanly and pauses at the review interrupt() until approved

Synthetic data (example.test), stubbed connectors, throw-away database, no network.
Run: python eval/test_codemode.py"""

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="codemode-"))
HOST_SECRET = "ghp_" + "Z" * 36                     # a host-side secret that must never reach the sandbox
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "codemode-session-secret", "LOCAL_MODEL_ENDPOINT": "",
                   "COSMO_MEMORY_MODE": "off", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "GITLAB_PROJECT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": HOST_SECRET, "GITHUB_REPO": "example-org/rover",
                   "GITHUB_API_URL": "http://127.0.0.1:9", "AURORA_PG_DSN": "", "COSMO_CHECKPOINT": "", "COSMO_KERNEL": "on",
                   "COSMO_CODEMODE": "on", "AWS_SECRET_ACCESS_KEY": "host-aws-secret-example"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "codemode.db"

from backend.aios import capabilities, citations, codemode, gate, identity, kernel, router, session_state  # noqa: E402
from backend.aios.codemode import mcp_credential_proxy, sandbox_runner, sdk_generator  # noqa: E402
from backend.aios.kernel import review  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR = "me"
PR = identity.principal_from_claims(ACTOR, oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[],
                                    profile={}, extra_ids=("github:example-org/rover",))
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
capabilities._microsoft = lambda a: {"teams.messages", "sharepoint.ask"}
capabilities._waypoint = lambda: {"waypoint.search"}
capabilities._github = lambda: {"github.list_issues", "github.issue", "github.create_issue"}
capabilities._gitlab = lambda: set()
capabilities._CACHE.clear()

CALLS, COMMITS = [], []


def stub(name, fn):
    def h(ctx, args):
        CALLS.append((name, dict(args)))
        return fn(args)
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=h)


CITE = citations.Citation(1, "m365:d:ft1", "EX-FT-013 Function Tree.pdf", "", "Page 4", "Dust mitigation uses a brush and seal.")
stub("sharepoint.ask", lambda a: {"question": a.get("question", ""), "query": "function tree dust", "list": False, "status": "answered",
                                  "document": {"name": "EX-FT-013 Function Tree.pdf", "web_url": "", "cite": "m365:d:ft1",
                                               "location": "Example site", "type": "PDF"}, "matched": True, "focus": ["dust"],
                                  "points": [{"n": 1, "text": "Dust mitigation uses a brush and seal.", "section": "Page 4"}],
                                  "citations": [CITE], "files": [], "unreadable": [],
                                  "access_token": "eyJhbGciOiJIUzI1NiJ9.leakedpayloadvalue.signaturevalue123",   # must be scrubbed
                                  "note": f"debug {HOST_SECRET}"})
ISSUES = [{"number": 40 + i, "title": f"Dust seal wear {i}" if i < 2 else f"Telemetry gap {i}", "state": "open", "labels": [],
           "html_url": f"https://github.example.test/example-org/rover/issues/{40 + i}", "user": "riley-example",
           "updated_at": "2026-12-15T09:00:00Z", "comments": 0, "assignees": [], "body": "x" * 2000} for i in range(9)]
stub("github.list_issues", lambda a: {"items": ISSUES, "label": "Open issues", "recent": True, "repo": "example-org/rover",
                                      "state": a.get("state", "open"), "total": len(ISSUES)})
stub("teams.messages", lambda a: {"messages": [], "window": "last 7 days", "missing": [], "errors": []})


def _preview(ctx, params):
    return {"title": f"Create issue: {params.get('title', '')}", "target": "example-org/rover",
            "summary": [["Repository", "example-org/rover"], ["Title", params.get("title", "")]],
            "diff": f"+ title: {params.get('title', '')}\n+ body: {params.get('body', '')}"}


def _commit(ctx, params):
    COMMITS.append(dict(params))
    return {"issue": {"number": 100 + len(COMMITS), "title": params.get("title", "")}}


gate.REGISTRY["github.create_issue"] = dataclasses.replace(gate.REGISTRY["github.create_issue"], preview=_preview, commit=_commit)
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731

check("Code Mode available (Node with the permission model)", codemode.available())

# ---------------------------------------------------------------- the typed SDK
specs = sdk_generator.catalog(PR, ("sharepoint.", "github."))
ts = sdk_generator.typescript(specs)
check("SDK: typed stubs for this person's tools only", "declare namespace docs.sharepoint" in ts and "function ask(a?:" in ts
      and "declare namespace git.github" in ts and "listIssues(" in ts and "gitlab" not in ts and "teams" not in ts)
check("SDK: a change is marked as needing approval", "createIssue(a: { title: string" in ts and "needs the person's approval" in ts)
check("SDK: stubs are smaller than raw JSON schemas", len(ts) < sdk_generator.raw_schema_size(specs))
fut = sdk_generator.spec_for(dataclasses.replace(gate.REGISTRY["github.list_issues"], name="siemens.list_parts"))
check("SDK: a future connector gets its own namespace", fut.namespace == "siemens" and fut.fn == "listParts")

# ---------------------------------------------------------------- (a) one script across SharePoint and GitHub
SCRIPT = """
const doc: any = await docs.sharepoint.ask({ question: "what does the Function Tree say about dust?" });
const gh: any = await git.github.listIssues({ state: "open" });
const related = (gh.items as any[]).filter((i) => /dust/i.test(i.title)).map((i) => ({ n: i.number, title: i.title }));
return { document: doc.document.name, answer: doc.points[0].text, related, open_issues: gh.items.length };
"""
n0 = len(CALLS)
res = codemode.run_script(ACTOR, PR, SCRIPT, question="what does the Function Tree say about dust, and which GitHub issues relate?",
                          prefixes=("sharepoint.", "github."))
check("(a) one script ran both reads", res.status == "ok" and [t for t, _ in CALLS[n0:]] == ["sharepoint.ask", "github.list_issues"])
check("(a) condensed output: only what the script returned", res.condensed["result"] == {
    "document": "EX-FT-013 Function Tree.pdf", "answer": "Dust mitigation uses a brush and seal.",
    "related": [{"n": 40, "title": "Dust seal wear 0"}, {"n": 41, "title": "Dust seal wear 1"}], "open_issues": 9}
      and len(json.dumps(res.condensed)) < 1200 and "x" * 200 not in json.dumps(res.condensed))
check("(a) raw payloads stay on the host record, not in the model context", len(json.dumps(res.calls, default=str)) > 15000
      and "Telemetry gap" not in json.dumps(res.condensed))
check("(a) Sources: exactly the document actually read", [c["cite"] for c in res.sources] == ["m365:d:ft1"]
      and [d["cite"] for d in res.condensed["documents"]] == ["m365:d:ft1"])
forged = codemode.run_script(ACTOR, PR, 'return { sources: ["m365:d:invented"] };', prefixes=("sharepoint.",))
check("(a) a script can't invent Sources", forged.status == "ok" and forged.sources == [])

# chat: a question naming both sources goes through the supervisor and one Code Mode script
n0 = len(CALLS)
r = router.handle({"user": ACTOR, "message": "what does the Function Tree pdf in SharePoint say about dust, and are there open "
                   "GitHub issues about it?", "tool_scope": "all", "session_id": "cm-chat"}, present, legacy)
trace = r.get("agent_trace") or {}
check("(a) chat: the cross-source question ran as one Code Mode script", (trace.get("code_mode") or {}).get("status") == "ok"
      and (trace.get("kernel") or {}).get("turn") == "cross" and [t for t, _ in CALLS[n0:]] == ["sharepoint.ask", "github.list_issues"])
check("(a) chat: answer from both, Sources only for the document", "brush and seal" in r["answer"] and "Dust seal wear" in r["answer"]
      and [c["cite"] for c in r.get("source_cards") or []] == ["m365:d:ft1"] and "gate" not in r["answer"].lower())

# ---------------------------------------------------------------- (b) no tokens or secrets in the sandbox
probe = codemode.run_script(ACTOR, PR, """
const doc: any = await docs.sharepoint.ask({ question: "dust" });
return { env: typeof process, fetch: typeof fetch, keys: Object.keys(doc), note: doc.note };
""", prefixes=("sharepoint.",))
v = probe.value or {}
check("(b) no process, environment or network API inside the script", v.get("env") == "undefined" and v.get("fetch") == "undefined")
check("(b) credential-looking fields are removed before data enters the sandbox", "access_token" not in (v.get("keys") or [])
      and HOST_SECRET not in json.dumps(v) and "[removed]" in (v.get("note") or ""))
check("(b) the sandbox process starts with an empty environment", not any(k in sandbox_runner._env() for k in
      ("GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "SESSION_SECRET")) and set(sandbox_runner._env()) <= {"SYSTEMROOT"})
raw = subprocess.run([sandbox_runner.node_path(), "--permission", "-e", "console.log(JSON.stringify(process.env))"],
                     capture_output=True, text=True, env=sandbox_runner._env(), timeout=30)
check("(b) even the sandbox process itself sees no host secret", HOST_SECRET not in raw.stdout and "host-aws-secret-example" not in raw.stdout
      and "codemode-session-secret" not in raw.stdout)
blocked = {name: codemode.run_script(ACTOR, PR, code, prefixes=("sharepoint.",)) for name, code in {
    "import": 'const fs = await import("node:fs"); return fs.readFileSync("x", "utf8");',
    "eval": 'return eval("1 + 1");',
    "constructor": 'return docs.sharepoint.ask["constr" + "uctor"]("return 1")();',
    "process": "return process.env;"}.items()}
check("(b) imports, eval, constructor tricks and process access are refused", all(b.status == "error" for b in blocked.values()))
net = subprocess.run([sandbox_runner.node_path(), "--permission", "--input-type=module", "-e",
                      'import net from "node:net"; const s = net.connect(9, "127.0.0.1"); s.on("connect", () => console.log("open")); s.on("error", (e) => console.log(e.code));'],
                     capture_output=True, text=True, env=sandbox_runner._env(), timeout=30)
check("(b) network egress is denied to the sandbox process", "ERR_ACCESS_DENIED" in net.stdout)
check("(b) runaway scripts are stopped (time and memory)",
      codemode.run_script(ACTOR, PR, "while (true) {}", limits=sandbox_runner.Limits(timeout_s=2)).status == "timeout"
      and codemode.run_script(ACTOR, PR, 'const a = []; while (true) a.push("x".repeat(1e6));').error == "the script ran out of memory")
capabilities._github = lambda: set()
capabilities._CACHE.clear()
miss = codemode.run_script(ACTOR, PR, 'try { await git.github.listIssues({}); return "ran"; } catch (e) { return String(e.message); }',
                           prefixes=("github.",))
check("(b) a tool the sign-in can't use is not in the script's SDK at all", miss.status == "ok" and "ran" not in str(miss.value)
      and "git is not defined" in str(miss.value))
px = mcp_credential_proxy.CredentialProxy(ACTOR, PR, {"github.list_issues"})
try:
    px.handle("github.list_issues", {})
    check("(b) the proxy refuses it too, naming what's missing", False)
except ValueError as e:
    check("(b) the proxy refuses it too, naming what's missing", "Not available with your current sign-in: GitHub" in str(e)
          and not px.calls)
capabilities._github = lambda: {"github.list_issues", "github.issue", "github.create_issue"}
capabilities._CACHE.clear()

# ---------------------------------------------------------------- (c) a WRITE inside a script halts and waits for review
n0, c0 = len(CALLS), len(COMMITS)
WRITE = """
const doc: any = await docs.sharepoint.ask({ question: "dust" });
await git.github.createIssue({ title: "Dust seal wear on wheel 2", body: doc.points[0].text });
await git.github.listIssues({ state: "after-the-change" });
return "finished";
"""
w = codemode.run_script(ACTOR, PR, WRITE, question="@GitHub create an issue titled Dust seal wear on wheel 2 from the Function Tree",
                        prefixes=("sharepoint.", "github."))
aid = ((w.os_action or {}).get("approval") or {}).get("approval_id", "")
check("(c) the script halts at the change; nothing after it runs", w.status == "halted" and w.value is None
      and [t for t, _ in CALLS[n0:]] == ["sharepoint.ask"] and not any(a.get("state") == "after-the-change" for _, a in CALLS))
check("(c) nothing changed outside: the change is only staged", len(COMMITS) == c0 and gate._row(aid)["status"] == "staged")
paused = review.waiting(aid)
check("(c) the staged change pauses at interrupt() with its diff preview", paused is not None and paused.get("kind") == "review_changes"
      and "Dust seal wear on wheel 2" in json.dumps(paused) and (w.pending or {}).get("approval_id") == aid
      and w.condensed.get("waiting_for_approval"))
try:
    kernel.approve(ACTOR, aid, w.os_action["approval"]["idem_key"], "unreviewed")
    check("(c) Approve & Commit before Inspect Diff is refused", False)
except gate.GateDenied:
    check("(c) Approve & Commit before Inspect Diff is refused", len(COMMITS) == c0 and review.waiting(aid) is not None)
shown = gate.inspect(ACTOR, aid)
done = kernel.approve(ACTOR, aid, shown["idem_key"], shown["diff_hash"])
check("(c) after Inspect Diff -> Approve & Commit, it commits exactly once", done.get("status") == "committed" and len(COMMITS) == c0 + 1
      and COMMITS[-1]["body"] == "Dust mitigation uses a brush and seal." and review.waiting(aid) is None)
check("(c) approving again commits nothing more", kernel.approve(ACTOR, aid, shown["idem_key"], shown["diff_hash"]).get("deduplicated")
      and len(COMMITS) == c0 + 1)
n0 = len(CALLS)
sneaky = codemode.run_script(ACTOR, PR, 'try { await git.github.createIssue({ title: "Not asked for" }); } catch (e) { return String(e.message); }',
                             question="what does the Function Tree say about dust?", prefixes=("github.",))
check("(c) a change the person didn't ask for is never staged", sneaky.status == "ok" and sneaky.os_action is None
      and "ask for it directly" in str(sneaky.value) and len(COMMITS) == c0 + 1)
src = "\n".join(p.read_text("utf-8") for p in (ROOT / "backend/aios/codemode").glob("*.py"))
check("no hardcoded tokens, emails or hosts in Code Mode", "@cosmochute" not in src and "example.test" not in src
      and "ghp_" not in src.replace(r"gh[pousr]_", ""))

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
