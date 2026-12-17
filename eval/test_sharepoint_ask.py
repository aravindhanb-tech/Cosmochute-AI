"""@Microsoft document questions: answered from SharePoint / OneDrive files, never from the Teams @mentions check.
A synthetic PDF (example data) is built in memory and served through a stubbed Microsoft Graph, so the real
download -> PDF text extraction -> passage selection -> citation path runs. No network, throw-away database.
Run: python eval/test_sharepoint_ask.py"""

import dataclasses
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="sp-ask-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "spask", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "off",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_TOKEN": "", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "CLOUD_BEDROCK_ENABLED": "false"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "spask.db"

from backend.aios import capabilities, gate, identity, router, session_state, workflows  # noqa: E402
from backend.aios.cosmo_native import policy  # noqa: E402
from backend.connectors import m365_client, ms_oauth  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


def make_pdf(lines):
    """A minimal one-page PDF with real text objects (readable by any PDF text extractor)."""
    esc = lambda t: t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")  # noqa: E731
    body = "BT /F1 11 Tf 50 780 Td 14 TL " + " ".join(f"({esc(t)}) Tj T*" for t in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(body)} >>\nstream\n{body}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


COS_PDF = make_pdf([
    "EX-COS-001 Concept of Operations, Example Lander",
    "1 Purpose. This document describes how the Example Lander is operated from launch to end of mission.",
    "2 Landing site selection. The landing site shall be selected from three candidate sites with slopes below eight degrees.",
    "Landing site selection is confirmed by the operations team twelve hours before descent.",
    "3 Power. The lander operates on solar power during the lunar day and on battery during the night.",
    "Battery depth of discharge is kept below sixty percent to preserve cycle life.",
])
BLANK_PDF = make_pdf([])
SPRINT_PDF = make_pdf(["Rover sprint notes", "Wheel design reviewed against obstacle crossing constraints on the mission plan.",
                       "Next sprint covers the lander interface."])
DRIVE = "b!exampledrive"
FILES = {
    "it-cos": {"name": "EX-COS-001 Concept of Operations.pdf", "bytes": COS_PDF, "summary": "concept of operations landing power"},
    "it-scan": {"name": "Site Survey Scan.pdf", "bytes": BLANK_PDF, "summary": "scanned site survey"},
    "it-sprint": {"name": "Rover Sprint Notes.pdf", "bytes": SPRINT_PDF, "summary": "obstacle crossing lander sprint"},
    "it-folder": {"name": "Programmes", "bytes": b"", "summary": "", "folder": True},
}
SEARCHES = []


def fake_search(actor_id, query, size=10):
    SEARCHES.append(query)
    q = query.replace("filetype:pdf", "").lower().split()
    out = []
    for iid, f in FILES.items():
        hay = (f["name"] + " " + f["summary"]).lower()
        if q == ["*"] or not q or any(t in hay for t in q) or ("filetype:pdf" in query and f["name"].endswith(".pdf") and not q):
            out.append({"id": iid, "drive_id": DRIVE, "name": f["name"], "is_folder": bool(f.get("folder")),
                        "web_url": f"https://example.sharepoint.test/sites/Example/Shared Documents/Plans/{f['name']}",
                        "cite": f"m365:{DRIVE}:{iid}", "summary": f["summary"], "modified": "2026-12-01T10:00:00Z"})
    return out


m365_client.search_files = fake_search
m365_client.list_sites = lambda a, s="": [{"name": "Example Site"}, {"name": "Example Programmes"}]
m365_client.item_metadata = lambda a, d, i: {"id": i, "drive_id": d, "name": FILES[i]["name"], "cite": f"m365:{d}:{i}",
                                             "web_url": f"https://example.sharepoint.test/sites/Example/Shared Documents/Plans/{FILES[i]['name']}"}
m365_client._authorize = lambda *a, **k: None
m365_client._need = lambda *a, **k: None
ms_oauth.download_item = lambda a, d, i, mx: ({"name": FILES[i]["name"]}, FILES[i]["bytes"])
workflows._require_ms = lambda a: None
workflows._has_cap = lambda a, cap: True

ACTOR, OID = "me", str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[], profile={})
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
capabilities._microsoft = lambda a: {"sharepoint.ask", "sharepoint.brief", "teams.mentions", "teams.messages", "calendar.meetings"}
capabilities._CACHE.clear()

MENTION_CALLS = []


def mentions(ctx, args):
    MENTION_CALLS.append(args)
    return {"mentions": [], "total": 0, "window": "last 30 days", "missing": [{"part": "@mentions in team channels", "permission": "ChannelMessage.Read.All",
                                                                             "scope": "ChannelMessage.Read.All"}], "errors": []}


gate.REGISTRY["teams.mentions"] = dataclasses.replace(gate.REGISTRY["teams.mentions"], handler=mentions)
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(msg, sid, scope="all"):
    r = router.handle({"user": ACTOR, "message": msg, "tool_scope": scope, "session_id": sid}, present, legacy)
    tools = [s["tool"] for s in (r.get("agent_trace") or {}).get("steps") or []]
    return r, tools


def clean(r):
    a = r.get("answer") or ""
    return "mentioned you" not in a and "ChannelMessage.Read.All" not in a and "gate" not in a.lower()


r, tools = chat("@Microsoft what does the COS document say about landing site selection?", "s1")
check("@Microsoft document question goes to SharePoint, not Teams @mentions", tools == ["sharepoint.ask"] and not MENTION_CALLS)
check("answer quotes the PDF's landing-site text", "three candidate sites" in r["answer"] and "twelve hours before descent" in r["answer"])
check("answer names the document and where it lives", "EX-COS-001 Concept of Operations.pdf" in r["answer"] and "Example site" in r["answer"])
check("Sources panel shows the SharePoint PDF that was cited", r.get("sources") == [f"m365:{DRIVE}:it-cos"]
      and (r.get("source_cards") or [{}])[0].get("tool_name") == "SharePoint")
check("no Teams @mention text or permission note", clean(r))

r2, tools2 = chat("what does it say about the battery?", "s1")
check("follow-up stays on the same SharePoint PDF", tools2 == ["sharepoint.ask"] and "sixty percent" in r2["answer"]
      and "landing site" not in r2["answer"].lower())
st = session_state.load(session_state.key_for(PR, {"session_id": "s1"}))
check("shared session state keeps the document open", (session_state.doc_lock(st) or {}).get("ref") == f"m365:{DRIVE}:it-cos")

r3, tools3 = chat("do I have any PDFs in SharePoint?", "s3", scope="m365")
check("@Microsoft 365 file listing: lists the PDFs, no Sources (nothing was read)", tools3 == ["sharepoint.ask"]
      and "EX-COS-001 Concept of Operations.pdf" in r3["answer"] and not r3.get("sources") and "Programmes" not in r3["answer"])

r4, tools4 = chat("@Microsoft what does the zebra crossing plan say?", "s4")
check("no match: says which SharePoint / OneDrive places were searched", tools4 == ["sharepoint.ask"]
      and "Example Site" in r4["answer"] and "OneDrive" in r4["answer"] and not r4.get("sources") and clean(r4))

r5, tools5 = chat("@Microsoft what is in the site survey scan?", "s5")
check("found but unreadable: says so plainly", tools5 == ["sharepoint.ask"] and "Site Survey Scan.pdf" in r5["answer"]
      and "couldn't read" in r5["answer"] and not r5.get("sources") and clean(r5))

r6, tools6 = chat("COS", "s6", scope="m365")
check("a bare document name under @Microsoft 365 reads that document", tools6 == ["sharepoint.ask"]
      and "EX-COS-001" in r6["answer"] and r6.get("sources"))

r8, tools8 = chat("lander", "s8", scope="m365")
check("a bare word no file title carries: lists the candidates and asks, reads nothing", tools8 == ["sharepoint.ask"]
      and "Which one do you mean" in r8["answer"] and not r8.get("sources"))
r9, tools9 = chat("@Microsoft what does the zebra crossing guide say?", "s9")
check("a file mentioning one word in passing is not passed off as the answer", "found no document" in r9["answer"]
      and "Wheel design" not in r9["answer"] and not r9.get("sources"))

capabilities._microsoft = lambda a: {"sharepoint.ask", "sharepoint.brief", "teams.mentions", "teams.messages",
                                     "calendar.meetings", "index.answer"}
capabilities._CACHE.clear()
r10, tools10 = chat("what does the Concept of Operations say about battery depth of discharge?", "s10")
check("All tools: the synced index has nothing, so SharePoint is read live and answers from the PDF",
      "index.answer" in tools10 and "sharepoint.ask" in tools10 and "sixty percent" in r10["answer"]
      and "won't guess" not in r10["answer"] and r10.get("sources") == [f"m365:{DRIVE}:it-cos"])

n = len(MENTION_CALLS)
r7, tools7 = chat("@Microsoft who mentioned me in teams?", "s7")
check("explicit Teams mention question still checks Teams @mentions", set(tools7) == {"teams.mentions"} and len(MENTION_CALLS) > n)

d = policy.decide("what does the COS document say about power?", session_state.empty(),
                  ["sharepoint.ask", "teams.mentions", "index.answer"], "m365")
check("Cosmo model path routes the same question to SharePoint", d["calls"] and d["calls"][0][0] == "sharepoint.ask")
check("searches ran against SharePoint / OneDrive files", any("COS" in s for s in SEARCHES))

from backend.aios import sharepoint_ask as _spa  # noqa: E402
check("recent work lists my recent files, not a search for 'work recently'",
      _spa.wants_recent("What documents did I work on recently in SharePoint?") and _spa.wants_recent("which files did I edit this week"))
check("a topic question with 'latest' still searches", not _spa.wants_recent("what does the latest ICD say about power")
      and not _spa.wants_recent("recent PDFs about thermal"))

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
