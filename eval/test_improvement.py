"""Phase 5: self-improving loop.

  (a) editing a staged change distills a preference into Living Memory, without touching procedural playbooks
  (b) a Code Mode run that recovers from a failure creates a pending_review candidate skill (never active by itself)
  (c) the trajectory exporter strips secrets and personal data, and drops a trajectory when anything survives

Synthetic data (example.test), stubbed connectors, throw-away state, no network.
Run: python eval/test_improvement.py"""

import dataclasses
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="improve-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "improve-session-secret-value", "LOCAL_MODEL_ENDPOINT": "",
                   "LOCAL_MODEL_ID": "", "COSMO_MEMORY_MODE": "on", "MICROSOFT_ALLOWED_ACCOUNTS": "a@example.test,b@example.test",
                   "COSMO_MODEL_PROVIDER": "none", "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": "gh-test-token-value-0001", "GITHUB_REPO": "example-org/rover",
                   "GITHUB_API_URL": "http://127.0.0.1:9", "AURORA_PG_DSN": "", "COSMO_CHECKPOINT_DSN": "", "COSMO_CHECKPOINT": "",
                   "COSMO_KERNEL": "on", "COSMO_CODEMODE": "on", "COSMO_MEMORY_DSN": "", "COSMO_MEMORY_QUEUE_URL": "",
                   "COSMO_MEMORY_EVENT_BUS": "", "BEDROCK_MODEL_ID": "", "COSMO_LOCAL_MODEL_HOSTS": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "improve.db"

from backend.aios import capabilities, codemode, gate, identity, router, studio  # noqa: E402
from backend.aios.improvement import fast_loop, scrub as scrubber, trajectory_exporter  # noqa: E402
from backend.aios.improvement import store as istore  # noqa: E402
from backend.aios.memory import consolidator, living_memory  # noqa: E402
from backend.aios.procedural_memory import store as pm_store  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


A = identity.principal_from_claims("alice", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="a@example.test", groups=[],
                                   profile={}, extra_ids=("github:example-org/rover",))
B = identity.principal_from_claims("bob", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="b@example.test", groups=[],
                                   profile={}, extra_ids=("github:example-org/rover",))
PRS = {"alice": A, "bob": B}
identity.resolve_principal = lambda a, **k: PRS[a]
gate.identity.resolve_principal = lambda a, **k: PRS[a]
store.users = lambda: [{"user_id": u, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                        "is_primary_role": True} for u in PRS]
store.user = lambda uid: next(x for x in store.users() if x["user_id"] == uid)
capabilities._microsoft = lambda a: {"teams.messages"}
capabilities._github = lambda: {"github.list_issues", "github.issue", "github.create_issue"}
capabilities._CACHE.clear()
COMMITS, FLAKY = [], {"fail_all": True}


def stub(name, fn):
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=lambda ctx, args: fn(args))


ISSUES = [{"number": 40 + i, "title": f"Dust seal wear {i}", "state": "open", "labels": [], "html_url": "", "user": "riley-example",
           "updated_at": "2026-12-15T09:00:00Z", "comments": 0, "assignees": [], "body": "x"} for i in range(6)]


def list_issues(a):
    if a.get("state") == "all" and FLAKY["fail_all"]:
        raise RuntimeError("GitHub API returned 502")
    return {"items": ISSUES, "label": "Open issues", "recent": True, "repo": "example-org/rover", "state": a.get("state", "open"),
            "total": len(ISSUES)}


stub("github.list_issues", list_issues)
gate.REGISTRY["github.create_issue"] = dataclasses.replace(
    gate.REGISTRY["github.create_issue"],
    preview=lambda ctx, p: {"title": f"Create issue: {p.get('title', '')}", "target": "example-org/rover",
                            "summary": [["Repository", "example-org/rover"], ["Title", p.get("title", "")]],
                            "diff": f"+ title: {p.get('title', '')}\n+ body: {p.get('body', '')}"},
    commit=lambda ctx, p: (COMMITS.append(dict(p)), {"issue": {"number": 100 + len(COMMITS), "title": p.get("title", "")}})[1])
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def drain():
    consolidator.worker().drain(15)
    fast_loop.worker().drain(15)


def chat(user, msg, sid):
    r = router.handle({"user": user, "message": msg, "tool_scope": "all", "session_id": sid}, present, legacy)
    drain()
    return r


def procedural_snapshot():
    from backend.aios.db import conn

    with conn() as c:
        tables = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name like 'pm_%'")]
        rows = {t: [tuple(r) for r in c.execute(f"select * from {t}")] for t in tables}
    skills = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT / ".claude/skills").rglob("*") if p.is_file()}
    return hashlib.sha256(json.dumps([rows, skills], sort_keys=True, default=str).encode()).hexdigest(), rows


# seed procedural memory with a real verified run (its own recorder and synthesis), so there is something to protect
from backend.aios import agent  # noqa: E402
from backend.aios.procedural_memory import ops  # noqa: E402

_q = "Any open issues in the rover repo?"
_steps = [agent.Step("github.list_issues", {"state": "open"}, "plan")]
_sess = ops.begin("alice", A, _q, _steps)
agent.Run("alice", A, recorder=_sess.recorder).call(_steps[0], _q)
ops.finish(_sess, True)
before_hash, before_rows = procedural_snapshot()
check("setup: procedural memory has a verified playbook", len(before_rows.get("pm_procedures", [])) >= 1)

# ---------------------------------------------------------------- (a) edits to a staged change
r = chat("alice", "@GitHub create an issue titled Wheel test slipped with the body The wheel test that was planned for Wednesday has "
                  "slipped again because the rig was not ready and we are going to have to move it to Friday this week!!", "w1")
aid = r["envelope"]["pending_approval"]["approval_id"]
first = gate.inspect("alice", aid)
check("(a) the staged change offers its wording for editing", set(first["editable"]) == {"title", "body"})
try:
    gate.revise("bob", aid, {"title": "Hijacked"})
    check("(a) only the requester can edit it", False)
except gate.GateDenied:
    check("(a) only the requester can edit it", True)
try:
    gate.revise("alice", aid, {"repo": "other-org/other"})
    check("(a) only wording can be edited, not the target", False)
except gate.GateDenied:
    check("(a) only wording can be edited, not the target", True)
before_hash, _ = procedural_snapshot()
edited = gate.revise("alice", aid, {"title": "[Bug] Wheel test slipped", "body": "- Rig not ready\n- Moved to Friday"})
drain()
check("(a) the edit is previewed again and must be reviewed again", edited["status"] == "staged" and "[Bug] Wheel test slipped" in edited["diff"]
      and edited["diff_hash"] != first["diff_hash"])
try:
    gate.approve_and_commit("alice", aid, first["idem_key"], first["diff_hash"])
    check("(a) approving the old review is refused", False)
except gate.GateDenied:
    check("(a) approving the old review is refused", True)
prefs = {r_["subject_key"]: r_["value"] for r_ in living_memory.recall(A, k=40)}
check("(a) the edit taught a title style", prefs.get("style:github_title_prefix") == "[Bug]")
check("(a) the edit taught a format and length preference", prefs.get("pref:format") == "bullet points" and prefs.get("style:length") == "concise")
check("(a) nothing was learned for anyone else", not any(r_["subject_key"].startswith(("style:", "pref:format")) for r_ in living_memory.recall(B, k=40)))
after_hash, after_rows = procedural_snapshot()
check("(a) procedural playbooks and skills are untouched", before_hash == after_hash)
check("(a) a wording edit creates no candidate playbook", istore.rows("select * from improvement_candidates") == [])
ins = gate.inspect("alice", aid)
done = gate.approve_and_commit("alice", aid, ins["idem_key"], ins["diff_hash"])
check("(a) the edited version is what commits", done["status"] == "committed" and COMMITS[-1]["title"] == "[Bug] Wheel test slipped")
r2 = chat("alice", "@GitHub create an issue titled Antenna hinge torque with the body Torque out of range", "w2")
aid2 = r2["envelope"]["pending_approval"]["approval_id"]
gate.revise("alice", aid2, {"title": "[Task] Antenna hinge torque"})
drain()
hist = living_memory.history(A, "style:github_title_prefix")
check("(a) a newer edit supersedes the older preference", [h["value"] for h in hist][:2] == ["[Task]", "[Bug]"] and hist[1]["superseded_by"])
# Studio edits
art = chat("alice", "make a dashboard of my open github issues", "s1")["studio_artifact"]
studio.patch(A, art["artifact_id"], [{"op": "remove", "path": "/tiles/0"}], author="human")
drain()
check("(a) a Studio edit teaches a preference", living_memory.current(A.audit_id, "pref:dashboard_hide:total") is not None)
os.environ["COSMO_MEMORY_MODE"] = "read_only"
n_before = len(istore.rows("select * from improvement_events"))
r3 = chat("alice", "@GitHub create an issue titled Cable chafe with the body Check the harness", "w3")
gate.revise("alice", r3["envelope"]["pending_approval"]["approval_id"], {"title": "[Bug] Cable chafe"})
drain()
check("(a) with learning paused, edits aren't captured", len(istore.rows("select * from improvement_events")) == n_before)
os.environ["COSMO_MEMORY_MODE"] = "on"

# ---------------------------------------------------------------- (b) Code Mode recovery -> pending_review candidate
check("setup: Code Mode is available", codemode.available())
SCRIPT = """
let r;
try { r = await git.github.listIssues({ state: "all" }); }
catch (e) { r = await git.github.listIssues({ state: "open" }); }
return { count: r.items.length };
"""
skills_before = procedural_snapshot()[0]
res = codemode.run_script("alice", A, SCRIPT, question="how many issues are there?")
drain()
check("(b) the script recovered and succeeded", res.status == "ok" and res.value == {"count": len(ISSUES)})
cands = fast_loop.candidates()
check("(b) a candidate skill is created, waiting for review", len(cands) == 1 and cands[0]["status"] == "pending_review"
      and "status: pending_review" in cands[0]["body_md"] and "github.list_issues" in cands[0]["body_md"])
check("(b) it describes the recovery (changed state)", "state" in cands[0]["body_md"] and "RuntimeError" in cands[0]["body_md"])
check("(b) it isn't active: procedural memory and skills unchanged", procedural_snapshot()[0] == skills_before)
codemode.run_script("bob", B, SCRIPT, question="issue count")
drain()
c2 = fast_loop.candidates()
check("(b) the same recovery again adds evidence, not a duplicate", len(c2) == 1 and c2[0]["evidence_count"] == 2)
FLAKY["fail_all"] = False
codemode.run_script("alice", A, SCRIPT, question="issue count")
drain()
check("(b) a clean run creates nothing new", fast_loop.candidates()[0]["evidence_count"] == 2)
try:
    fast_loop.promote(A, c2[0]["candidate_id"])
    check("(b) promotion needs an explicit confirmation", False)
except PermissionError:
    check("(b) promotion needs an explicit confirmation", True)
skills_tmp = TMP / "skills"
pr = fast_loop.promote(A, c2[0]["candidate_id"], confirm=True, skills_dir=skills_tmp)
check("(b) after explicit approval it becomes a team skill", pr["status"] == "approved" and Path(pr["skill"]).exists()
      and "status: approved" in Path(pr["skill"]).read_text("utf-8") and fast_loop.candidates() == [])
try:
    fast_loop.promote(A, c2[0]["candidate_id"], confirm=True, skills_dir=skills_tmp)
    check("(b) a reviewed candidate can't be promoted twice", False)
except ValueError:
    check("(b) a reviewed candidate can't be promoted twice", True)
check("(b) the recovered script is kept as a training trajectory", any(json.loads(t["record_json"]).get("recovered")
                                                                       for t in istore.rows("select * from improvement_trajectories where kind = 'code_mode'")))

# ---------------------------------------------------------------- (c) exporter: scrub, then fail closed
os.environ["COSMO_TEST_PROVIDER_API_KEY"] = "srv-secret-" + uuid.uuid4().hex
SECRET_SCRIPT = ("const h = { Authorization: 'Bearer abcDEF1234567890ghijkl' };\n// token ghp_" + "A" * 36 + " and glpat-" + "b" * 22 + "\n"
                 "// key AKIAABCDEFGHIJKLMNOP jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlLXZhbHVl\n"
                 "// mail riley@example.test phone +1 415 555 0134 password=hunter2222 " + os.environ["COSMO_TEST_PROVIDER_API_KEY"] + "\n"
                 "return 1;")
trajectory_exporter.record_code_mode(A, "email avery@example.test the count", SECRET_SCRIPT, [{"tool": "github.list_issues", "args": {}}])
trajectory_exporter._record(A, "route", {"request": "summarise the ITAR file", "decision": {"domain": "sharepoint_rag", "turn_kind": "fresh",
                                                                                           "reason": "new question"},
                                         "tools": ["sharepoint.ask"], "agents": ["sharepoint_rag"], "route": "documents",
                                         "body": "Export-controlled design details " * 20, "cited_documents": []},
                            verified=True, data_class="restricted")
raw = "\n".join(t["record_json"] for t in istore.rows("select record_json from improvement_trajectories"))
check("(c) secrets are scrubbed before anything is stored", "ghp_" not in raw and "hunter2222" not in raw and "riley@example.test" not in raw
      and os.environ["COSMO_TEST_PROVIDER_API_KEY"] not in raw)
out = trajectory_exporter.export(TMP / "dataset")
files = {n: (TMP / "dataset" / n).read_text("utf-8") for n in ("sft.jsonl", "rlvr.jsonl", "manifest.json")}
blob = files["sft.jsonl"] + files["rlvr.jsonl"]
check("(c) export writes SFT + RLVR JSONL and a manifest", out["kept"] > 0 and len(files["sft.jsonl"].splitlines()) == out["kept"]
      and len(files["rlvr.jsonl"].splitlines()) == out["kept"] and all(json.loads(x)["verifier"] for x in files["rlvr.jsonl"].splitlines()))
check("(c) tokens, bearer headers and API keys are gone", not re.search(r"ghp_|glpat-|AKIA[0-9A-Z]{16}|eyJhbGci|Bearer abc|hunter2222", blob))
check("(c) emails and phone numbers are gone", "@example.test" not in blob and "555 0134" not in blob and "[EMAIL]" in blob and "[PHONE]" in blob)
check("(c) the server's own secrets are gone", os.environ["COSMO_TEST_PROVIDER_API_KEY"] not in blob and os.environ["SESSION_SECRET"] not in blob
      and os.environ["GITHUB_TOKEN"] not in blob)
check("(c) Restricted document bodies are dropped", "Export-controlled design details" not in json.dumps(istore.rows("select * from improvement_trajectories")))
check("(c) people are pseudonymized", A.audit_id not in blob and B.audit_id not in blob and A.oid not in blob)
check("(c) leak detectors find nothing in the export", scrubber.leaks(blob) == [])
check("(c) trajectories cover routing, handoffs, Code Mode and approved changes",
      {"code_mode", "approved_change"} <= set(out["by_kind"]) and ({"route", "handoff"} & set(out["by_kind"])))
# fail closed: pretend the scrubber missed something; the detector must drop the trajectory
real = scrubber.scrub
istore_rows_before = len(istore.rows("select * from improvement_trajectories where verified = 1"))
with istore.LOCK, istore.conn() as c:
    c.execute("insert into improvement_trajectories (traj_id, owner_audit_id, kind, record_json, verified, data_class, created_at) "
              "values (?,?,?,?,?,?,?)", ("TR-unscrubbed", A.audit_id, "code_mode",
                                         json.dumps({"request": "x", "script": "fetch(u, {headers: {Authorization: 'Bearer zzzzzzzzzzzzzzzz1234'}}) // ghp_" + "Z" * 36,
                                                     "tools": ["github.list_issues"], "arg_keys": [[]], "recovered": False}), 1, "", "2026-12-16T00:00:00Z"))
trajectory_exporter.scrubber.scrub = lambda v, **k: v          # simulate a scrubber miss
sft, rlvr, man = trajectory_exporter.build()
trajectory_exporter.scrubber.scrub = real
check("(c) an unscrubbed token makes the exporter drop that trajectory", man["dropped"] >= 1 and "ZZZZZZZZ" not in json.dumps(sft)
      and not any("zzzzzzzz" in json.dumps(x) for x in sft) and any(k in man["dropped_reasons"] for k in ("github_token", "auth_header", "bearer")))
check("(c) with the scrubber in place the same record exports clean", "ghp_" not in json.dumps(trajectory_exporter.build()[0]))
with istore.LOCK, istore.conn() as c:
    c.execute("insert into improvement_trajectories (traj_id, owner_audit_id, kind, record_json, verified, data_class, created_at) "
              "values (?,?,?,?,?,?,?)", ("TR-broken", A.audit_id, "route", "{not json", 1, "", "2026-12-16T00:00:01Z"))
check("(c) a malformed trajectory is dropped, not exported", trajectory_exporter.build()[2]["dropped_reasons"].get("invalid", 0) >= 1)
os.environ["COSMO_MEMORY_MODE"] = "off"
check("(c) nothing is exported while learning is off", trajectory_exporter.build()[0] == [])
os.environ["COSMO_MEMORY_MODE"] = "on"
src = "\n".join(p.read_text("utf-8") for p in (ROOT / "backend/aios/improvement").glob("*.py"))
check("no hardcoded people, credentials or mock trajectories", "example.test" not in src and "@cosmochute" not in src
      and not re.search(r"ghp_[A-Za-z0-9]{20}|AKIA[0-9A-Z]{16}", src))
check("no internal jargon in user-facing messages", not re.search(r"\"[^\"]*\bgate\b[^\"]*\"", src.replace("backend.aios import gate", "")))

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
