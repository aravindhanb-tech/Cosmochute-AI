"""A bare file name ("<name>.pdf") finds and opens that file across SharePoint/OneDrive, WayPoint and Cosmo's library,
keeps the conversation on it for follow-ups, and says exactly what was checked when it isn't found. Synthetic
documents only (example.test), throw-away database, no network.
Run: python eval/test_doc_files.py"""

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="doc-files-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "doc-files", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "off",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_TOKEN": "", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "CLOUD_BEDROCK_ENABLED": "false"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "doc_files.db"

from backend.aios import agent, doc_files, gate, identity, index, router, session_state, untrusted  # noqa: E402
from backend.aios.cosmo_native import policy  # noqa: E402
from backend.connectors import ms_oauth, waypoint_session  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR, OID = "me", str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[], profile={})
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
ms_oauth.is_connected = lambda a: False                 # Microsoft and WayPoint not connected in this test
waypoint_session.connected = lambda a: False

DOC = "EX-PLAN-042"
index.upsert_document(
    source="local", source_ref=f"local:{DOC}@B", doc_id=DOC, title="Example Rover Test Plan", revision="B", release_status="released",
    data_class="general", acl=[f"user:{OID}"], acl_source="document access: general", passages=[
        {"section": "1 Scope", "text": "This plan covers the integrated mobility tests of the example rover. The tests verify "
                                        "wheel torque margins and slope climbing on regolith simulant before the design review."},
        {"section": "2 Test Setup", "text": "The rover is placed on a tilt table with a 25 degree slope. Each wheel motor is "
                                             "instrumented with torque sensors sampled at 100 Hz throughout the run."},
        {"section": "3 Pass Criteria", "text": "The rover shall climb a 20 degree slope at 5 cm/s with at least 30 percent torque "
                                                "margin on every wheel. Any wheel slip above 40 percent fails the test."}])
index.upsert_document(        # someone else's document: must never be found or opened
    source="local", source_ref="local:EX-SECRET-009@A", doc_id="EX-SECRET-009", title="Restricted Example", revision="A",
    release_status="released", data_class="general", acl=["user:someone-else"], acl_source="document access: restricted",
    passages=[{"section": "1", "text": "Restricted content that only another person may read. It must not appear anywhere."}])

present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(msg, sid="conv-doc"):
    return router.handle({"user": ACTOR, "message": msg, "tool_scope": "all", "session_id": sid}, present, legacy)


# ---------------------------------------------------------------- recognising a file name
check("name: bare file name", doc_files.filename_in(f"{DOC}_RevB.pdf") == f"{DOC}_RevB.pdf")
check("name: inside a sentence", doc_files.filename_in(f"summarise {DOC}_RevB.pdf for me") == f"{DOC}_RevB.pdf")
check("name: quoted name with spaces", doc_files.filename_in('open "Rover Test Plan v2.pdf"') == "Rover Test Plan v2.pdf")
check("name: whole message with spaces", doc_files.filename_in("Rover Test Plan v2.pdf") == "Rover Test Plan v2.pdf")
check("name: no file -> nothing", doc_files.filename_in("what does the plan say about slopes?") == "")
steps = agent.plan(f"{DOC}_RevB.pdf")[0]
check("route: bare .pdf -> documents.open_file (not a greeting)", [s.tool for s in steps] == ["documents.open_file"]
      and steps[0].args == {"filename": f"{DOC}_RevB.pdf"})
d = policy.decide(f"{DOC}_RevB.pdf", None, ["documents.open_file", "index.answer"], "all")
check("route: Cosmo model path also opens the file", d["calls"] == [("documents.open_file", {"filename": f"{DOC}_RevB.pdf"})])

# ---------------------------------------------------------------- found: overview with real Sources
r = chat(f"{DOC}_RevB.pdf")
a = r["answer"]
check("open: overview of the file, not a capability greeting", "Example Rover Test Plan" in a or DOC in a)
check("open: says where it was found and its revision", "Cosmo document library" in a and "revision B" in a)
check("open: cited points from the file", "[1]" in a and ("torque" in a or "slope" in a))
check("open: lists sections and offers follow-ups", "Sections:" in a and "section" in a.lower())
check("open: Sources shown because a real document was read", r.get("sources") == [f"local:{DOC}@B"])
check("open: no internal jargon", "gate" not in a.lower() and "I can help with your meetings" not in a)
st = session_state.load(session_state.key_for(PR, {"session_id": "conv-doc"}))
check("state: conversation locked onto the file", (st.get("doc_lock") or {}).get("ref") == f"local:{DOC}@B")

r = chat("what does section 3 say?")
check("follow-up: reads the asked section from the same file", "Section 3" in r["answer"] and "20 degree slope" in r["answer"]
      and r.get("sources") == [f"local:{DOC}@B"])
r = chat("what is the torque sampling rate?")
check("follow-up: question answered from the locked file", "100 Hz" in r["answer"])
r = chat("read section 9")
check("follow-up: missing section said plainly", "no section 9" in r["answer"])

# ---------------------------------------------------------------- not found / no access: say what was checked
r = chat("missing-report.pdf", sid="conv-miss")
a = r["answer"]
check("missing: clear not-found answer naming the file", "couldn't find **missing-report.pdf**" in a)
check("missing: each source and its state listed", "SharePoint / OneDrive" in a and "Microsoft isn't signed in" in a
      and "WayPoint" in a and "isn't connected" in a and "Cosmo document library" in a)
check("missing: no Sources and no greeting", not r.get("sources") and "I can help with your meetings" not in a)
r = chat("EX-SECRET-009_RevA.pdf", sid="conv-secret")
check("access: someone else's document is not found or shown", "Restricted content" not in r["answer"]
      and "couldn't find" in r["answer"] and not r.get("sources"))
st = session_state.load(session_state.key_for(PR, {"session_id": "conv-miss"}))
check("state: nothing locked when the file wasn't found", not st.get("doc_lock"))

# ---------------------------------------------------------------- permissions named when Microsoft lacks file access
ms_oauth.is_connected = lambda a: True
ms_oauth.token_scopes = lambda a: {"scopes": ["User.Read", "Chat.Read"], "source": "access token scp claim"}
res = doc_files.open_file(gate.Ctx(ACTOR, PR, untrusted.USER_INTENT), {"filename": "missing-report.pdf"})
sp = next(c for c in res["checked"] if c["source"] == "SharePoint / OneDrive")
check("permission: SharePoint reported as needing a Files permission", sp["status"] == "needs_permission" and "Files." in sp["note"])

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
