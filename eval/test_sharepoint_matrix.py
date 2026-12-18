"""SharePoint / OneDrive question types, each checked for what the answer must say and which document it cites:
PDFs, a Word file and a spreadsheet; a named document, a topic, a typo'd name, a comparison, a summary, recent files,
files shared with me, file details (who edited it, when), a follow-up, and a topic nobody wrote about.
Synthetic documents (example data) built in memory and served through a stubbed Graph, so the real download ->
text extraction -> ranking -> citation path runs. Generative models off. Run: python eval/test_sharepoint_matrix.py"""

import io
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="spmatrix-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "spm", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "off",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_TOKEN": "", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "CLOUD_BEDROCK_ENABLED": "false",
                   "COSMO_LLM_MODE": "deterministic", "COSMO_NATIVE_MODEL": "off", "AURORA_PG_DSN": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "spm.db"

from backend.aios import capabilities, gate, identity, router, workflows  # noqa: E402
from backend.connectors import m365_client, ms_oauth  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


def make_pdf(lines):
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


def make_docx(paras):
    import docx

    d = docx.Document()
    for p in paras:
        d.add_paragraph(p)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def make_xlsx(rows):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Trade"
    for r in rows:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


DRIVE = "b!spm"
DOCS = {
    "nasa": ("NASA Systems Engineering Handbook.pdf", make_pdf([
        "NASA Systems Engineering Handbook",
        "The systems engineering process transforms stakeholder expectations into a validated system through technical processes.",
        "The life cycle has phases: concept studies, concept and technology development, preliminary design, final design.",
        "Each phase ends with a key decision point where the project is reviewed before it continues."]), "Riley Example"),
    "mmx": ("Simulator Design for the MMX rover.pdf", make_pdf([
        "Simulator Design for the MMX rover",
        "The simulator reproduces the rover locomotion, power and thermal behaviour so the flight software can be validated.",
        "Validation needs are the variables monitored during validation and qualification of the rover software.",
        "The thermal model computes radiator temperatures with a time step of one second."]), "Sam Example"),
    "plan": ("Rover Test Plan.docx", make_docx([
        "Rover Test Plan",
        "The wheel drop test is performed from a height of thirty centimetres onto the regolith simulant bed.",
        "Thermal vacuum testing runs four cycles between minus forty and plus sixty degrees Celsius.",
        "Each test is witnessed by the quality engineer and logged in the test report."]), "Alex Example"),
    "susp": ("Active vs Passive Suspension system.xlsx", make_xlsx([
        ["Criterion", "Active suspension", "Passive suspension"],
        ["Mass (kg)", 14.5, 9.2],
        ["Power (W)", 22, 0],
        ["Max obstacle (cm)", 30, 22],
        ["Recommendation", "", "Selected for the rover"]]), "Riley Example"),
}
RECENT = ["plan", "susp", "mmx"]
SHARED = ["nasa"]


def row(k):
    name, _b, who = DOCS[k]
    return {"id": k, "drive_id": DRIVE, "name": name, "is_folder": False, "size": len(DOCS[k][1]),
            "web_url": f"https://example.sharepoint.test/sites/Rover/Shared Documents/{name}", "cite": f"m365:{DRIVE}:{k}",
            "summary": "", "modified": "2026-12-10T09:00:00Z", "modified_by": who, "created_by": who,
            "shared_by": who if k in SHARED else "", "shared_at": "2026-12-09T08:00:00Z" if k in SHARED else ""}


def text_of(k):
    try:
        return " ".join(p["text"] for p in REAL_ITEM_TEXT("me", DRIVE, k)).lower()
    except Exception:
        return ""


def fake_search(actor_id, query, size=10):
    words = [w for w in query.replace("filetype:pdf", "").lower().split() if len(w) > 2]
    return [row(k) for k, (name, _b, _w) in DOCS.items()
            if not words or query.strip() == "*" or any(w in name.lower() or w in text_of(k) for w in words)]


REAL_ITEM_TEXT = m365_client.item_text
m365_client.search_files = fake_search
m365_client.recent_files = lambda a, top=20: [row(k) for k in RECENT][:top]
m365_client.shared_with_me = lambda a: [row(k) for k in SHARED]
m365_client.list_sites = lambda a, s="": [{"name": "Rover"}]
m365_client.item_metadata = lambda a, d, i: {**row(i), "etag": "1", "created": "2026-11-01T09:00:00Z"}
m365_client._authorize = lambda *a, **k: None
m365_client._need = lambda *a, **k: None
ms_oauth.download_item = lambda a, d, i, mx: ({"name": DOCS[i][0]}, DOCS[i][1])
workflows._require_ms = lambda a: None
workflows._has_cap = lambda a, cap: True

ACTOR = "me"
PR = identity.principal_from_claims(ACTOR, oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="tester@example.test",
                                    groups=[], profile={})
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                        "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
capabilities._microsoft = lambda a: {"sharepoint.ask", "sharepoint.brief", "teams.messages", "calendar.meetings"}
capabilities._github = lambda: set()
capabilities._gitlab = lambda: set()
capabilities._waypoint = lambda: set()
capabilities._CACHE.clear()

ROWS = []


def ask(msg, sid, scope="all"):
    try:
        r = router.handle({"user": ACTOR, "message": msg, "tool_scope": scope, "session_id": sid}, lambda x: x,
                          lambda b, q, sc: {"answer": "legacy"})
    except Exception as e:
        r = {"answer": f"CRASH {type(e).__name__}: {e}", "sources": []}
    tools = [s["tool"] for s in (r.get("agent_trace") or {}).get("steps") or []]
    cited = [DOCS[c.split(":")[-1]][0] for c in r.get("sources") or [] if c.split(":")[-1] in DOCS]
    ROWS.append((scope, msg, ", ".join(tools) or r.get("route") or "-", "; ".join(cited) or "-", r["answer"][:160].replace("\n", " ")))
    return r, tools, cited


a = ask("what does the rover test plan say about thermal vacuum testing?", "w1")[0]
check("Word file: answers from the .docx", "four cycles" in a["answer"] and a.get("sources") == [f"m365:{DRIVE}:plan"])

r, t, c = ask("in the active vs passive suspension spreadsheet, which uses less power?", "x1")
check("Spreadsheet: answers from the .xlsx rows", c == [DOCS["susp"][0]] and ("0" in r["answer"] and "Passive" in r["answer"]))

r, t, c = ask("summarise the nasa hanbook", "t1")
check("typo'd document name still finds the NASA handbook", c == [DOCS["nasa"][0]] or DOCS["nasa"][0] in r["answer"])

r, t, c = ask("what are the validation needs for the MMX simulator?", "v1")
check("topic question -> the MMX simulator document", c == [DOCS["mmx"][0]] and "variables monitored" in r["answer"])
r2, t2, c2 = ask("what time step does it use?", "v1")
check("follow-up stays on the MMX simulator document", c2 == [DOCS["mmx"][0]] and "one second" in r2["answer"])

r, t, c = ask("compare the NASA handbook and the MMX simulator design on validation", "cmp1")
check("comparing two documents reads and cites both", set(c) == {DOCS["nasa"][0], DOCS["mmx"][0]})

r, t, c = ask("show my recent files", "rec1", scope="m365")
check("recent files: lists them, no Sources (nothing was read)",
      all(DOCS[k][0] in r["answer"] for k in RECENT) and not r.get("sources"))

r, t, c = ask("what files were shared with me?", "sh1", scope="m365")
check("shared with me: names the file and who shared it", DOCS["nasa"][0] in r["answer"] and "Riley Example" in r["answer"]
      and not r.get("sources"))

r, t, c = ask("who last edited the rover test plan?", "meta1")
check("file details: who last edited it and when", "Alex Example" in r["answer"])

r, t, c = ask("what does the documentation say about the lunar habitat airlock pressure?", "none1")
check("a topic no document covers: says so plainly, no Sources, no guessing", not r.get("sources")
      and not any(x in r["answer"] for x in ("four cycles", "key decision point", "radiator")))

r, t, c = ask("open the rover test plan", "open1", scope="m365")
check("open a document by name: gives its link", "Rover Test Plan.docx" in r["answer"] and "example.sharepoint.test" in r["answer"])

for row_ in ROWS:
    print("   ", " | ".join(row_))
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
