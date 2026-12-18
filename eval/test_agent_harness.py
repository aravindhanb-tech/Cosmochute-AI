"""Agent harness: a whole conversation across several SharePoint documents, Teams and the calendar, with every turn's
tool calls and chosen document recorded and checked. Generative models off (COSMO_LLM_MODE=deterministic).

What it guards against (each bug was seen in the live app):
  * an answer taken from the document read earlier when the new question is about another one
    ("simulator system on MMX rover" answered from the design-process PDF)
  * a follow-up ("what are the phases?", "what does it say about thermal?") losing the document it is about
  * the first document that matched a word winning over the one that answers (several PDFs all say "system")
  * Teams and calendar questions reaching document search, or showing document Sources
  * the same question under @Microsoft 365 behaving differently from All tools

Synthetic PDFs (example data) are built in memory and served through a stubbed Microsoft Graph, so the real
download -> text extraction -> candidate ranking -> citation path runs. Writes eval/agent_harness_report.md.
Run: python eval/test_agent_harness.py"""

import dataclasses
import datetime as dt
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="harness-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "harness", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "off",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_TOKEN": "", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "CLOUD_BEDROCK_ENABLED": "false",
                   "COSMO_LLM_MODE": "deterministic", "COSMO_NATIVE_MODEL": "off", "AURORA_PG_DSN": "", "COSMO_KERNEL": "on"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "harness.db"

from backend.aios import capabilities, gate, identity, router, workflows  # noqa: E402
from backend.connectors import m365_client, ms_oauth  # noqa: E402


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

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


DRIVE = "b!harness"
DOCS = {
    "mmx": ("MMX Rover Simulator System Description.pdf", [
        "MMX Rover Simulator System Description",
        "1 Overview. The MMX rover simulator system reproduces the rover locomotion, power and thermal behaviour on the ground.",
        "The simulator system runs the flight software in the loop against a terrain model of the Phobos surface.",
        "2 Thermal. The simulator models radiator temperatures with a time step of one second during the day cycle.",
        "3 Operators use the simulator to rehearse each drive sequence before it is uplinked to the rover."]),
    "nasa": ("NASA Systems Engineering Handbook.pdf", [
        "NASA Systems Engineering Handbook",
        "The systems engineering process transforms stakeholder expectations into a validated system through technical processes.",
        "The life cycle has phases: concept studies, concept and technology development, preliminary design, final design.",
        "Each phase ends with a key decision point where the project is reviewed before it continues."]),
    "boundaries": ("WorkingOnTheBoundaries Design Process.pdf", [
        "Working on the Boundaries: Philosophies and Practices of the Design Process",
        "The design philosophy favours simple robust systems over optimised fragile ones.",
        "Quality performance at least cost can be realized through the systems engineering process and competent teams.",
        "The system design process provides an orderly transformation of payload objectives into a vehicle design."]),
    "susp": ("Suspension System Trade-Off.pdf", [
        "Suspension System Trade-Off",
        "Active suspension adjusts wheel height with motors; passive suspension uses a rocker-bogie linkage.",
        "The passive suspension is lighter and needs no power, the active suspension climbs higher obstacles.",
        "The trade-off recommends the passive rocker-bogie system for the rover."]),
}
PDF = {k: make_pdf(lines) for k, (_n, lines) in DOCS.items()}


def fake_search(actor_id, query, size=10):
    """Like Graph full-text search: every file with any query word anywhere in it (several PDFs say "system")."""
    words = [w for w in query.replace("filetype:pdf", "").lower().split() if len(w) > 2]
    out = []
    for k, (name, lines) in DOCS.items():
        hay = (name + " " + " ".join(lines)).lower()
        if not words or query.strip() == "*" or any(w in hay for w in words):
            out.append({"id": k, "drive_id": DRIVE, "name": name, "is_folder": False,
                        "web_url": f"https://example.sharepoint.test/sites/Rover/Shared Documents/{name}",
                        "cite": f"m365:{DRIVE}:{k}", "summary": "", "modified": "2026-12-01T10:00:00Z"})
    return out


m365_client.search_files = fake_search
m365_client.list_sites = lambda a, s="": [{"name": "Rover"}]
m365_client.item_metadata = lambda a, d, i: {"id": i, "drive_id": d, "name": DOCS[i][0], "cite": f"m365:{d}:{i}",
                                             "web_url": f"https://example.sharepoint.test/sites/Rover/Shared Documents/{DOCS[i][0]}"}
m365_client._authorize = lambda *a, **k: None
m365_client._need = lambda *a, **k: None
ms_oauth.download_item = lambda a, d, i, mx: ({"name": DOCS[i][0]}, PDF[i])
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
capabilities._microsoft = lambda a: {"sharepoint.ask", "teams.messages", "teams.mentions", "calendar.meetings", "people.find",
                                     "calendar.meeting_detail"}
capabilities._github = lambda: set()
capabilities._gitlab = lambda: set()
capabilities._waypoint = lambda: set()
capabilities._CACHE.clear()
NOW = dt.datetime.now(dt.timezone.utc)
TEAMS_CALLS = []
_MSGS = [{"from": "Riley Example", "snippet": "Can we move the simulator review?", "when": NOW.isoformat(), "where": "Rover chat"},
         {"from": "Sam Example", "snippet": "E004 Sam Example Parent 01-Jan-1980 E004 Alex Example Parent 02-Feb-1982",
          "when": NOW.isoformat(), "where": "1:1 chat with Sam Example", "web_url": "https://teams.example.test/m/2",
          "body_md": "| E004 | Sam Example | Parent | 01-Jan-1980 |\n|---|---|---|---|\n| E004 | Alex Example | Parent | 02-Feb-1982 |"},
         {"from": "Sam Example", "snippet": "can you confirm this", "when": NOW.isoformat(), "where": "1:1 chat with Sam Example"}]


def _teams(c, a):
    TEAMS_CALLS.append(dict(a))
    who = (a.get("person") or "").lower()
    return {"messages": [m for m in _MSGS if not who or who in m["from"].lower()], "window": "last 7 days",
            "person": a.get("person", ""), "place": "", "topic": []}


gate.REGISTRY["teams.messages"] = dataclasses.replace(gate.REGISTRY["teams.messages"], handler=_teams)
_SIM_MEETING = {"subject": "Simulator thermal review", "start": (NOW + dt.timedelta(minutes=25)).isoformat(),
                "end": (NOW + dt.timedelta(minutes=85)).isoformat(), "organizer": {"name": "Riley Example", "email": "riley@example.test"},
                "you_organized": False, "your_response": "accepted", "teams_meeting": True, "online": True, "join_url": "",
                "web_link": "", "location": "", "event_id": "ev-sim", "ref": "ev-sim", "cancelled": False, "recurrence": "",
                "attendees": [{"name": "Sam Example", "email": "sam@example.test", "type": "required", "response": "accepted"},
                              {"name": "Tester", "email": "tester@example.test", "type": "required", "response": "accepted"}],
                "show_as": "busy", "importance": "normal", "has_attachments": False, "body_preview": ""}
gate.REGISTRY["calendar.meeting_detail"] = dataclasses.replace(gate.REGISTRY["calendar.meeting_detail"], handler=lambda c, a: {
    "meeting": dict(_SIM_MEETING), "agenda": "Walk through the radiator temperature model of the MMX rover simulator.",
    "agenda_flags": [], "attachments": [], "links": [], "chat": [], "related": []})
gate.REGISTRY["calendar.meetings"] = dataclasses.replace(gate.REGISTRY["calendar.meetings"], handler=lambda c, a: {
    "meetings": [{"subject": "Simulator review", "start": (NOW + dt.timedelta(days=1)).isoformat(), "end": (NOW + dt.timedelta(days=1, hours=1)).isoformat(),
                  "organizer": {"name": "Riley Example", "email": "riley@example.test"}, "you_organized": False, "your_response": "accepted", "attendees": [], "event_id": "ev1", "web_link": "", "online_url": "", "join_url": "", "teams_meeting": True, "online": True, "cancelled": False, "location": "", "response": "accepted"}],
    "window": "tomorrow", "when": "upcoming"})

ROWS = []


def turn(msg, sid, scope="all"):
    r = router.handle({"user": ACTOR, "message": msg, "tool_scope": scope, "session_id": sid}, lambda x: x,
                      lambda b, q, sc: {"answer": "legacy"})
    steps = (r.get("agent_trace") or {}).get("steps") or []
    tools = [s["tool"] for s in steps]
    doc = next((DOCS[c.split(":")[-1]][0] for c in r.get("sources") or [] if c.split(":")[-1] in DOCS), "")
    ROWS.append((scope, msg, ", ".join(tools) or "(none)", doc or "-", (r.get("agent_trace") or {}).get("planner") or r.get("route")))
    return r, tools, doc


# ---------------------------------------------------------------- one conversation, All tools
S = "conv-harness-1"
r1, t1, d1 = turn("could you please explain the nasa system engineering?", S)
check("1. NASA systems engineering -> the NASA handbook, through SharePoint", "sharepoint.ask" in t1 and d1 == DOCS["nasa"][0])
r2, t2, d2 = turn("what are the phases?", S)
check("2. follow-up 'what are the phases?' stays on the NASA handbook", d2 == DOCS["nasa"][0] and "concept studies" in r2["answer"])
r3, t3, d3 = turn("just i want to know about simulator system on MMX rover find it", S)
check("3. MMX rover simulator -> a fresh search that lands on the simulator description, not the open handbook",
      d3 == DOCS["mmx"][0] and "simulator" in r3["answer"].lower())
r4, t4, d4 = turn("what does it say about thermal?", S)
check("4. 'what does it say about thermal?' stays on the simulator description", d4 == DOCS["mmx"][0] and "radiator" in r4["answer"])
r5, t5, d5 = turn("compare active and passive suspension", S)
check("5. suspension -> the trade-off study (several PDFs say 'system'; the one that answers wins)", d5 == DOCS["susp"][0])
r6, t6, d6 = turn("who messaged me on teams?", S)
check("6. Teams question -> Teams only, no documents, no Sources", t6 and all(t.startswith("teams.") for t in t6)
      and not r6.get("sources") and "Riley Example" in r6["answer"])
r7, t7, d7 = turn("what meetings do I have tomorrow?", S)
check("7. calendar question -> calendar only, no document search, no Sources", t7 and all(t.startswith("calendar.") for t in t7)
      and not r7.get("sources"))
r8, t8, d8 = turn("what does the working on the boundaries document say about design philosophy?", S)
check("8. a named document -> that document", d8 == DOCS["boundaries"][0] and "simple robust" in r8["answer"])
r9, t9, d9 = turn("explain the simulator system again", S)
check("9. back to the simulator after other topics -> the simulator description", d9 == DOCS["mmx"][0])

# ---------------------------------------------------------------- a Teams follow-up about one person's chat (screenshot)
S3 = "conv-harness-3"
turn("could you please explain the nasa system engineering?", S3)
turn("who messaged me on teams?", S3)
n = len(TEAMS_CALLS)
rt, tt, dt_ = turn("what he asked me about can u confirm this ?", S3)
check("Teams follow-up 'what he asked me … confirm this' reads that person's chat, not documents",
      tt and all(t.startswith("teams.") for t in tt) and not rt.get("sources")
      and any((c.get("person") or "") == "Sam Example" for c in TEAMS_CALLS[n:]) and "E004" in rt["answer"])

check("a message sent as a table is shown as a table, quoted under its line", "> | E004 | Sam Example" in rt["answer"])
check("no snapshot card unless asked", "```teams-message" not in rt["answer"])
rs, ts, ds = turn("could u take screenshot of that message", S3)
check("'take a screenshot of that message' shows that one message as a Teams card, from Teams, no Sources",
      ts and all(t.startswith("teams.") for t in ts) and "```teams-message" in rs["answer"] and "Sam Example" in rs["answer"]
      and "E004" in rs["answer"] and not rs.get("sources"))
S4 = "conv-harness-4"
turn("show my messages from Sam", S4)
rq, tq, dq = turn("could u take screenshot of that message with the table", S4)
check("a snapshot after 'messages from Sam' keeps Sam and picks the message sent as a table",
      "```teams-message" in rq["answer"] and '"from": "Sam Example"' in rq["answer"] and "| E004 |" in rq["answer"]
      and "Riley" not in rq["answer"])
ru, tu, du = turn("what does the suspension trade-off recommend?", S3)
check("after a Teams follow-up, a document question goes back to documents (no Teams carry-over)",
      du == DOCS["susp"][0] and not any(t.startswith("teams.") for t in tu))
rv, tv, dv = turn("what meetings do I have tomorrow?", S3)
rw, tw, dw = turn("who is organising it?", S3)
check("a calendar follow-up ('who is organising it?') stays on the calendar, not the open document",
      tw and all(t.startswith("calendar.") for t in tw) and not rw.get("sources"))
rx, tx, dx = turn("thanks", S3)
check("'thanks' after all that runs no tool", not tx)

# ---------------------------------------------------------------- prep pack for a meeting (from the reminder's button)
S5 = "conv-harness-5"
rp, tp, dp = turn('Prepare me for the meeting "Simulator thermal review" on today', S5)
check("prep pack: reads the meeting, then each attendee's recent messages and files on its topic",
      "calendar.meeting_detail" in tp and "teams.messages" in tp and "sharepoint.ask" in tp and "**Prep pack**" in rp["answer"])
check("prep pack: what an attendee asked you is under 'Waiting on you'", "**Waiting on you**" in rp["answer"]
      and "can you confirm this" in rp["answer"])
check("prep pack: the simulator document on the meeting's topic is listed (not read, so no Sources)",
      "MMX Rover Simulator System Description.pdf" in rp["answer"] and not rp.get("sources"))
check("prep pack: you are never listed as an attendee to catch up with", "**Tester**" not in rp["answer"])
rn, tn, dn = turn("what meetings do I have tomorrow?", S5)
check("no prep pack unless you ask to prepare", "**Prep pack**" not in rn["answer"])

# ---------------------------------------------------------------- the screenshot, under @Microsoft 365
S2 = "conv-harness-2"
turn("could you please explain the nasa system engineering?", S2, scope="m365")
rb, tb, db = turn("just i want to know about simulator system on MMX rover find it", S2, scope="m365")
check("@Microsoft 365: the MMX question after the NASA one -> the simulator description", db == DOCS["mmx"][0])
check("@Microsoft 365: never the capability blurb for a real question", "I can help with your meetings" not in rb["answer"])

check("every document answer cites only the document it read", all(len({c for c in (r.get("sources") or [])}) <= 1
                                                                   for r in (r1, r2, r3, r4, r5, r8, r9)))
check("no turn used a generative model", all(row[4] not in ("cosmo model", "bedrock tool use") for row in ROWS))

report = ["# Agent harness: tools and documents per turn", "", "| scope | question | tools called | document | decided by |",
          "|---|---|---|---|---|"] + [f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in ROWS]
(ROOT / "eval" / "agent_harness_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
for row in ROWS:
    print("   ", " | ".join(str(x) for x in row))
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
