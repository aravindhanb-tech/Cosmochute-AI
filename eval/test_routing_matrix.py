"""Routing matrix: many kinds of real questions, each in a fresh conversation, with the tools the agent must reach for and
the ones it must never touch. Catches the agent "calling the wrong harness": a document question answered from Teams,
a Teams question answered from a PDF, a chat question sent to Git, small talk running a search.

Tool calls are intercepted where the agent executes them (agent.Run.call), so this checks the agent's own choice,
with every app connected and generative models off. Writes eval/routing_matrix_report.md.
Run: python eval/test_routing_matrix.py"""

import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="matrix-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "matrix", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "off",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_TOKEN": "", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "CLOUD_BEDROCK_ENABLED": "false",
                   "COSMO_LLM_MODE": "deterministic", "COSMO_NATIVE_MODEL": "off", "AURORA_PG_DSN": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "matrix.db"

from backend.aios import agent, capabilities, gate, identity, router  # noqa: E402

ACTOR = "me"
PR = identity.principal_from_claims(ACTOR, oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="tester@example.test",
                                    groups=[], profile={})
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                        "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
ALL = set(gate.REGISTRY)
capabilities._microsoft = lambda a: {t for t in ALL if t.split(".")[0] in ("teams", "calendar", "sharepoint", "people", "documents",
                                                                           "index", "brief", "notifications", "approvals")}
capabilities._gitlab = lambda: {t for t in ALL if t.startswith(("gitlab.", "ops.", "git."))}
capabilities._waypoint = lambda: {t for t in ALL if t.startswith(("waypoint.", "ontology."))}
capabilities._github = lambda: set()
capabilities._CACHE.clear()

CALLS: list[str] = []


def _call(self, step, q):
    CALLS.append(step.tool)
    out = {"tool": step.tool, "status": "skipped", "skipped": "(routing matrix: not executed)"}
    self.steps.append({"tool": step.tool, "args": step.args, "why": step.why, "status": "skipped", "summary": "", "ms": 0,
                       "retry": False, "human": ""})
    self.calls.append((step.tool, step.args, None))
    return out


agent.Run.call = _call

ACTION_TOOL = {"brief": "sharepoint.brief"}
DOCS = ("sharepoint.", "index.", "documents.")
TEAMS = ("teams.",)
CAL = ("calendar.",)
GIT = ("gitlab.", "git.", "ops.", "github.")
WP = ("waypoint.",)
NOTHING = ()
# question, scope, must use one of (prefixes; () = no tool at all), must never use (prefixes)
WRITES = ("calendar.book_meeting", "teams.send_message", "sharepoint.upload_share")
CASES = [
    # meetings: questions about what exists never become actions; actions only when asked
    ("who booked a meeting with me", "all", ("calendar.meetings", "calendar.bookings"), WRITES + DOCS),
    ("show my meeting invites", "all", ("calendar.meetings", "calendar.bookings"), WRITES + DOCS),
    ("who is in the JG <> AB Catchup meeting", "all", ("calendar.meeting_detail",), ("teams.members",) + WRITES + DOCS),
    ("do i have a meeting with janhavi", "all", ("calendar.meetings",), WRITES + DOCS),
    ("cancel my 4pm meeting", "all", ("calendar.meetings",), WRITES + DOCS),
    ("what meetings are left today", "all", ("calendar.meetings",), WRITES + DOCS + TEAMS),
    ("can you book a meeting with amit tomorrow at 3pm", "all", ("calendar.book_meeting",), DOCS + TEAMS),
    ("send a message to amit saying the review is done", "all", ("teams.send_message",), DOCS + CAL),
    ("send the rover test plan to amit", "all", ("teams.send_message",), ("calendar.",)),
    ("send the Simulator Design for the MMX rover pdf to janhavi", "all", ("teams.send_message",), ("calendar.", "sharepoint.ask", "index.")),
    ("show my messages from amit", "all", ("teams.messages",), WRITES + DOCS),
    ("what did janhavi ask me", "all", ("teams.messages",), WRITES + DOCS + CAL),
    ("is amit waiting on me for anything", "all", ("teams.messages",), WRITES + DOCS),
    ("did i attend the JG <> AB Catchup meeting", "all", ("calendar.meetings",), WRITES + DOCS + TEAMS),
    # documents
    ("could you please explain the nasa system engineering?", "all", DOCS, TEAMS + CAL + GIT + WP),
    ("just i want to know about simulator system on MMX rover", "all", DOCS, TEAMS + CAL + GIT + WP),
    ("what does the Concept of Operations say about battery depth of discharge?", "all", DOCS, TEAMS + CAL + GIT),
    ("compare active and passive suspension", "all", DOCS, TEAMS + CAL + GIT + WP),
    ("summarise the thermal design document", "all", DOCS, TEAMS + CAL + GIT),
    ("what are the verification phases in the systems engineering handbook", "all", DOCS, TEAMS + CAL + GIT),
    ("find the rover wheel design pdf", "all", DOCS, TEAMS + CAL + GIT),
    ("what is a key decision point", "m365", DOCS, TEAMS + CAL + GIT + WP),
    ("explain the rocker bogie trade off", "m365", DOCS, TEAMS + CAL + GIT + WP),
    # teams
    ("who messaged me on teams?", "all", TEAMS, DOCS + GIT + WP),
    ("any new messages from Amit?", "all", TEAMS, DOCS + GIT + WP),
    ("what did Riley say yesterday?", "all", TEAMS, DOCS + GIT + WP),
    ("who mentioned me in teams?", "all", TEAMS, DOCS + GIT + WP),
    ("show my personal chats", "all", TEAMS, DOCS + GIT + WP),
    ("brief me on my personal chat with Amit", "all", TEAMS, DOCS + GIT + WP),
    ("what was discussed in the rover channel", "all", TEAMS, DOCS + GIT + WP),
    ("summarise my unread chats", "all", TEAMS, DOCS + GIT + WP),
    # calendar
    ("what meetings do I have tomorrow?", "all", CAL, DOCS + GIT + WP),
    ("do I have any calls later today", "all", CAL, DOCS + GIT + WP),
    ("wats on my cal tmrw", "all", CAL, DOCS + GIT + WP),
    ("when is Riley free on Friday?", "all", CAL, DOCS + GIT + WP),
    # git / ci
    ("show open merge requests", "all", GIT, DOCS + TEAMS + CAL),
    ("why did the pipeline fail?", "all", GIT, DOCS + TEAMS + CAL),
    # waypoint
    ("which requirements are not verified?", "all", WP, DOCS + TEAMS + CAL + GIT),
    ("show change requests in waypoint", "all", WP, DOCS + TEAMS + CAL + GIT),
    # brief / approvals / notifications
    ("Summarize today's brief and pending approvals", "all", ("brief.", "approvals."), DOCS + GIT),
    ("what did I miss?", "all", ("brief.", "notifications.", "teams.", "calendar."), DOCS + GIT + WP),
    ("what needs my approval?", "all", ("approvals.",), DOCS + TEAMS + GIT),
    # small talk: no tools
    ("hi", "all", NOTHING, DOCS + TEAMS + CAL + GIT + WP),
    ("thanks", "all", NOTHING, DOCS + TEAMS + CAL + GIT + WP),
    ("what can you do?", "all", NOTHING, DOCS + TEAMS + CAL + GIT + WP),
    ("who are you", "all", NOTHING, DOCS + TEAMS + CAL + GIT + WP),
]

PASS, FAIL, ROWS = [], [], []
for i, (q, scope, want, never) in enumerate(CASES):
    CALLS.clear()
    try:
        r = router.handle({"user": ACTOR, "message": q, "tool_scope": scope, "session_id": f"matrix-{i}"}, lambda x: x,
                          lambda b, qq, sc: {"answer": "legacy"})
        err = ""
    except Exception as e:  # a crash is a failure too
        r, err = {}, f"{type(e).__name__}: {e}"
    calls = list(CALLS)
    if r.get("route") == "actions":            # an explicit action (e.g. a SharePoint brief) runs outside agent.Run.call
        calls += [ACTION_TOOL.get(n, n) for n, _m in agent.plan(q)[1]]
    ok_want = (not calls) if want == NOTHING else any(c.startswith(want) for c in calls)
    ok_never = not any(c.startswith(never) for c in calls) if never else True
    ok = ok_want and ok_never and not err
    (PASS if ok else FAIL).append(q)
    ROWS.append((scope, q, ", ".join(calls) or "(none)", "ok" if ok else ("CRASH " + err if err else "WRONG")))
    print(("PASS " if ok else "FAIL ") + f"[{scope}] {q} -> {', '.join(calls) or '(no tool)'}" + (f"  {err}" if err else ""))

(ROOT / "eval" / "routing_matrix_report.md").write_text(
    "# Routing matrix: the tools the agent chose per question\n\n| scope | question | tools | result |\n|---|---|---|---|\n"
    + "\n".join(f"| {a} | {b} | {c} | {d} |" for a, b, c, d in ROWS) + "\n", encoding="utf-8")
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
