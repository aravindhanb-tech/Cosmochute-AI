"""Checkpoint 1: the server-driven ui_blocks contract, end to end, with every model call switched off.

  1. POST /api/turn returns a schema-valid TurnResponse for each app: Outlook Calendar, Teams, SharePoint (Docling
     excerpts), GitLab, WayPoint, and Cosmo's durable approvals (Inspect Diff -> Approve & Commit).
  2. The 3-turn sequence: daily brief -> "what about the meeting explain to me ?" -> "what's on the agenda?" resolves to
     the same Graph event id and shows the explicit empty-agenda note.
  3. Sources only when a document was actually read (never Calendar, Teams, GitLab, WayPoint lists or approvals).
  4. Follow-ups resolve typed references across tools (event_id, chat_id, mr_iid, doc_id, waypoint_task_id, approval_id).
  5. schemas/ui_blocks.schema.json matches the Pydantic models; each response validates against the file itself.
  6. GET /api/stream delivers approval_pending / approval_committed / turn_progress over real SSE to the right person only.
  7. Teams Adaptive Cards come from the same blocks; no audio fields, no internal jargon.

Synthetic example.test data, stubbed connectors, throw-away database, no network.
Run: python eval/test_ui_blocks.py"""

import dataclasses
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="uiblocks-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "uiblocks", "LOCAL_MODEL_ENDPOINT": "", "LOCAL_MODEL_ID": "",
                   "COSMO_MEMORY_MODE": "off", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "GITLAB_PROJECT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": "", "GITHUB_REPO": "", "AURORA_PG_DSN": "",
                   "COSMO_CHECKPOINT_DSN": "", "COSMO_CHECKPOINT": "", "COSMO_KERNEL": "on", "BEDROCK_MODEL_ID": "",
                   "BEDROCK_MODEL_ID_LIGHT": "", "BEDROCK_MODEL_ID_HEAVY": "", "COSMO_BEDROCK_MAX_TIER": "", "COSMO_LOCAL_MODEL_HOSTS": "",
                   "COSMO_STREAM_ALERT_SECONDS": "0"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "uiblocks.db"

import jsonschema  # noqa: E402
from pydantic import TypeAdapter  # noqa: E402

from backend.aios import agent, capabilities, citations, gate, identity, kernel, m365_tools, router, session_state  # noqa: E402
from backend.aios.kernel import supervisor  # noqa: E402
from backend.aios.protocol import events, teams_adapter, turn, ui_blocks as U  # noqa: E402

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
capabilities._microsoft = lambda a: {"calendar.meetings", "calendar.meeting_detail", "calendar.get_meeting_details", "teams.messages",
                                     "teams.mentions", "sharepoint.ask", "sharepoint.brief"}
capabilities._github = lambda: set()
capabilities._gitlab = lambda: {"gitlab.list_mrs", "gitlab.mr_inspect", "gitlab.pipelines", "gitlab.list_issues", "gitlab.merge_mr"}
capabilities._waypoint = lambda: {"waypoint.recent", "waypoint.search", "waypoint.requirement", "waypoint.change_requests", "waypoint.projects"}
capabilities._CACHE.clear()

# ---------------------------------------------------------------- stubbed Microsoft Graph (real calendar tool code runs)
TODAY = agent._today()
EVENT_ID = "AAMkADExampleEvent002="
EVENT = {
    "id": EVENT_ID, "subject": "Lander Design Sync", "isOrganizer": False, "isCancelled": False, "type": "singleInstance",
    "start": {"dateTime": f"{TODAY.isoformat()}T15:00:00.0000000", "timeZone": "UTC"},
    "end": {"dateTime": f"{TODAY.isoformat()}T15:45:00.0000000", "timeZone": "UTC"},
    "organizer": {"emailAddress": {"name": "Morgan Example", "address": "morgan@example.test"}},
    "attendees": [{"type": "required", "status": {"response": "accepted"}, "emailAddress": {"name": "Avery Example", "address": "avery@example.test"}},
                  {"type": "optional", "status": {"response": "none"}, "emailAddress": {"name": "Quinn Example", "address": "quinn@example.test"}}],
    "isOnlineMeeting": True, "onlineMeetingProvider": "teamsForBusiness",
    "onlineMeeting": {"joinUrl": "https://teams.example.test/l/meetup-join/lander"}, "webLink": "https://outlook.example.test/item/lander",
    "responseStatus": {"response": "accepted"}, "location": {"displayName": "Microsoft Teams Meeting"}, "bodyPreview": "",
    "body": {"contentType": "html", "content": "<div>________________________________</div><div>Microsoft Teams meeting</div>"},
    "recurrence": None, "showAs": "tentative", "importance": "high", "hasAttachments": False,
}
PATHS: list[str] = []


class FakePerms(m365_tools.Perms):
    def graph(self, path, part):
        PATHS.append(path)
        return dict(EVENT) if path.startswith(f"/me/events/{EVENT_ID}") else None

    def pages(self, path, part, max_pages=5):
        PATHS.append(path)
        return [dict(EVENT)] if path.startswith("/me/calendarView") else []


m365_tools.Perms.load = classmethod(lambda cls, actor_id: FakePerms(actor_id, ["Calendars.Read", "User.Read"], "test"))


def stub(name, fn):
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=lambda ctx, args: fn(args))


stub("teams.messages", lambda a: {"messages": [{"ref": "t1", "chat_id": "19:example-chat@thread.v2", "from": "Riley Example",
                                                "where": "Rover Ops", "kind": "chat", "when": "2026-12-16T08:00:00Z",
                                                "snippet": "Wheel test moved to Friday", "web_url": ""}],
                                  "window": "last 7 days", "total": 1, "missing": [], "errors": []})
MR = {"provider": "gitlab", "number": 7, "title": "Tighten battery DoD guard", "state": "open", "draft": False, "author": "avery",
      "head_ref": "fix/dod-guard", "base_ref": "main", "ci": "success", "merge_status": "mergeable", "html_url": "https://gitlab.example.test/rover/-/merge_requests/7"}
stub("gitlab.list_mrs", lambda a: {"items": [MR]})
stub("gitlab.mr_inspect", lambda a: {"mr": MR, "files": [{"filename": "power/dod.py", "status": "modified", "additions": 12, "deletions": 3}],
                                     "pipelines": [{"id": 901, "status": "success", "ref": "fix/dod-guard", "html_url": ""}], "body": "",
                                     "cross_check": {"ids": {"requirements": [], "change_requests": []}, "requirements": [], "specs": [],
                                                     "thread": [], "denied": []}})
REQ = {"req_id": "EX-PWR-004", "title": "Battery depth of discharge", "project": "Example Rover", "verification": "open",
       "updated_at": "2026-12-15T09:00:00Z"}
stub("waypoint.recent", lambda a: {"requirements": [REQ], "change_requests": [{"crn_id": "CRN-12", "change_type": "Edit", "project": "Example Rover",
                                                                               "status": "open", "requirement_id": "EX-PWR-004"}],
                                   "total_requirements": 1, "project": "", "recent": True, "query": "", "unverified": False})
CITE = citations.Citation(1, "m365:d:i1", "EX-COS-001 Concept of Operations.pdf", "B", "Page 1", "The lander runs on solar power by day.")
stub("sharepoint.ask", lambda a: {"question": a.get("question", ""), "status": "answered", "list": False, "matched": True, "focus": ["power"],
                                  "document": {"name": "EX-COS-001 Concept of Operations.pdf", "web_url": "", "cite": "m365:d:i1", "revision": "B"},
                                  "points": [{"n": 1, "text": "The lander runs on solar power by day.", "section": "Page 1"}],
                                  "tables": [{"page": 2, "columns": ["Mode", "Power (W)"], "rows": [["Day", "120"], ["Night", "15"]]}],
                                  "citations": [CITE], "files": [], "unreadable": []})
stub("index.answer", lambda a: {"ok": False, "answer": "", "citations": [], "dropped": [], "context_tokens": 0, "hits": []})
COMMITS = []
gate.REGISTRY["gitlab.merge_mr"] = dataclasses.replace(
    gate.REGISTRY["gitlab.merge_mr"],
    preview=lambda ctx, p: {"title": f"Merge MR !{p.get('number')}", "target": "example-group/rover",
                            "summary": [["Merge request", f"!{p.get('number')}"], ["Into", "main"]], "diff": f"merge !{p.get('number')} into main"},
    commit=lambda ctx, p: COMMITS.append(p) or {"merged": True, "number": p.get("number")})

present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731
CHAT = lambda b: router.handle(b, present, legacy)  # noqa: E731
SCHEMA = json.loads(U.SCHEMA_PATH.read_text("utf-8"))
TURN_SCHEMA = {"$defs": SCHEMA["$defs"], **SCHEMA["$defs"]["TurnResponse"]}
TA_TURN = TypeAdapter(U.TurnResponse)


def ask(msg, thread):
    out = turn.handle({"user": ACTOR, "message": msg, "thread_id": thread, "tool_scope": "all"}, CHAT)
    TA_TURN.validate_python(out)                                             # the Pydantic contract
    jsonschema.validate(out, TURN_SCHEMA)                                    # the exported JSON Schema itself
    return out


def blocks(out, kind):
    return [b for b in out["ui_blocks"] if b["type"] == kind]


def tools(out):
    return [c["tool"] for c in out["tool_run"]["calls"]]


def snap(thread):
    return supervisor.snapshot(session_state.key_for(PR, {"session_id": thread}))


def clean(out):
    text = json.dumps(out).lower()
    return " gate " not in f" {out['answer_markdown'].lower()} " and not any(f'"{k}"' in text for k in ("audio", "tts", "speech", "audio_url"))


# ---------------------------------------------------------------- 5. one schema, in sync
check("5. schemas/ui_blocks.schema.json is exactly what the Pydantic models export",
      SCHEMA == json.loads(json.dumps(U.schema(), sort_keys=True)))
check("5. the schema names every block type", all(f'"{t}"' in json.dumps(SCHEMA) for t in U.BLOCK_TYPES))

# ---------------------------------------------------------------- 2. brief -> meeting detail -> empty agenda
q_live = events.subscribe(ACTOR)
t1 = ask("Summarize today's brief and pending approvals", "thread-brief")
b1 = blocks(t1, "daily_brief")
check("2. turn 1: one daily_brief with today's meeting and 0 pending approvals",
      len(b1) == 1 and [m["event_id"] for m in b1[0]["meetings"]] == [EVENT_ID] and b1[0]["pending_approvals"] == 0)
check("2. turn 1: Calendar + approvals only, served by mcp_calendar_mail; no Sources, no document refusal",
      {"calendar.meetings", "approvals.pending"} <= set(tools(t1)) and not any(t.startswith(("sharepoint.", "index.", "documents."))
                                                                                for t in tools(t1)) and not t1["sources"]
      and "released document" not in t1["answer_markdown"].lower()
      and next(c for c in t1["tool_run"]["calls"] if c["tool"] == "calendar.meetings")["server"] == "mcp_calendar_mail")
check("2. turn 1: TurnResponse ids", t1["thread_id"] == "thread-brief" and t1["turn_id"].startswith("turn-") and t1["trace_id"]
      and t1["active_source"] == "calendar")
n_paths = len(PATHS)
t2 = ask("what about the meeting explain to me ?", "thread-brief")
md = blocks(t2, "meeting_detail")
check("2. turn 2: resolves to turn 1's event id (GET /me/events/{id}), no calendar window",
      tools(t2) == ["calendar.get_meeting_details"] and md and md[0]["event_id"] == EVENT_ID
      and not any(p.startswith("/me/calendarView") for p in PATHS[n_paths:]) and not blocks(t2, "daily_brief"))
check("2. turn 2: organizer, attendees with RSVP, join link, status, importance",
      md and md[0]["organizer"] == {"name": "Morgan Example", "email": "morgan@example.test"}
      and [(a["name"], a["rsvp"], a["role"]) for a in md[0]["attendees"]] == [("Avery Example", "Accepted", "required"), ("Quinn Example", "Pending", "optional")]
      and md[0]["join_url"] == "https://teams.example.test/l/meetup-join/lander" and md[0]["status"] == "Tentative" and md[0]["importance"] == "high")
t3 = ask("what's on the agenda?", "thread-brief")
md3 = blocks(t3, "meeting_detail")
check("2. turn 3: the same meeting, with the explicit empty-agenda note", md3 and md3[0]["event_id"] == EVENT_ID and md3[0]["agenda"] == []
      and md3[0]["agenda_note"] == "No agenda or description was included in this calendar invite."
      and "No agenda or description was included in this calendar invite." in t3["answer_markdown"])
s = snap("thread-brief")
check("4. SharedGraphState.active_refs carries the event id", (s.get("active_refs") or {}).get("event_id") == EVENT_ID)
check("2. no Sources and no jargon across the three turns", not (t1["sources"] or t2["sources"] or t3["sources"]) and all(map(clean, (t1, t2, t3))))

# ---------------------------------------------------------------- 1. every app through POST /api/turn
tt = ask("who messaged me in teams?", "thread-teams")
tb = blocks(tt, "teams_summary")
check("1. Teams -> teams_summary (chat id kept), no Sources", tb and tb[0]["items"][0]["chat_id"] == "19:example-chat@thread.v2"
      and not tt["sources"] and next(c for c in tt["tool_run"]["calls"])["server"] == "mcp_teams")
check("4. Teams chat id in active_refs", (snap("thread-teams").get("active_refs") or {}).get("chat_id") == "19:example-chat@thread.v2")

tg = ask("show my gitlab merge requests", "thread-gitlab")
check("1. GitLab -> gitlab_mr_status, no Sources", blocks(tg, "gitlab_mr_status") and blocks(tg, "gitlab_mr_status")[0]["items"][0]["mr_iid"] == 7
      and not tg["sources"])
tg2 = ask("explain that merge request in gitlab", "thread-gitlab")
g2 = blocks(tg2, "gitlab_mr_status")
check("4. 'explain that merge request' resolves to MR !7 (mr_iid) and opens its diff", tools(tg2) == ["gitlab.mr_inspect"]
      and g2 and g2[0]["files"][0]["path"] == "power/dod.py" and g2[0]["pipelines"][0]["pipeline_id"] == 901
      and (snap("thread-gitlab").get("active_refs") or {}).get("mr_iid") == "7")

tw = ask("what's new in waypoint?", "thread-wp")
wb = blocks(tw, "waypoint_milestone")
check("1. WayPoint -> waypoint_milestone (requirement + change request), no Sources", wb
      and {(i["waypoint_task_id"], i["kind"]) for i in wb[0]["items"]} == {("EX-PWR-004", "requirement"), ("CRN-12", "change_request")}
      and not tw["sources"] and (snap("thread-wp").get("active_refs") or {}).get("waypoint_task_id") in ("EX-PWR-004", "CRN-12"))

ts = ask("what does the COS pdf in SharePoint say about power?", "thread-docs")
db = blocks(ts, "docling_excerpt")
check("1. SharePoint -> docling_excerpt with the Docling table", db and db[0]["doc_id"] == "m365:d:i1"
      and db[0]["tables"][0]["columns"] == ["Mode", "Power (W)"] and db[0]["excerpts"][0]["section"] == "Page 1")
check("3. Sources only here: the one document actually read", [x["doc_id"] for x in ts["sources"]] == ["m365:d:i1"]
      and ts["sources"][0]["origin"] == "sharepoint" and ts["sources"][0]["title"] == "EX-COS-001 Concept of Operations.pdf"
      and ts["sources"][0]["revision"] == "B" and (snap("thread-docs").get("active_refs") or {}).get("doc_id") == "m365:d:i1")

# ---------------------------------------------------------------- 1/6. durable approvals: staged -> pending -> committed
ta = ask("merge MR !7 in gitlab", "thread-approve")
ad = blocks(ta, "approval_diff")
aid = (ta.get("pending_approval") or {}).get("approval_id", "")
check("1. a staged change -> approval_diff + pending_approval, nothing committed", bool(aid) and ad and ad[0]["approval_id"] == aid
      and ad[0]["steps"] == ["Inspect Diff", "Approve & Commit"] and ad[0]["idempotency_key"] and not COMMITS and not ta["sources"])
check("4. approval_id in active_refs", (snap("thread-approve").get("active_refs") or {}).get("approval_id") == aid)
tq = ask("pending approvals?", "thread-queue")
check("1. the brief counts it from the durable queue", blocks(tq, "daily_brief") and blocks(tq, "daily_brief")[0]["pending_approvals"] == 1
      and any(b["approval_id"] == aid for b in blocks(tq, "approval_diff")))
from backend import server  # noqa: E402

shown = gate.inspect(ACTOR, aid)                                                      # step 1: Inspect Diff
done = server._announce_decision(ACTOR, kernel.approve(ACTOR, aid, shown["idem_key"], shown["diff_hash"]))   # step 2
check("1. Approve & Commit commits exactly once", done.get("status") == "committed" and len(COMMITS) == 1)
seen = []
while not q_live.empty():
    seen.append(q_live.get_nowait()["event"])
kinds = [e["event"] for e in seen]
check("6. events: turn_progress started/done, approval_pending, approval_committed", "approval_pending" in kinds and "approval_committed" in kinds
      and {"started", "done"} <= {e.get("stage") for e in seen if e["event"] == "turn_progress"}
      and next(e for e in seen if e["event"] == "approval_committed")["approval_id"] == aid)
events.unsubscribe(ACTOR, q_live)

# ---------------------------------------------------------------- 6. real SSE over HTTP, per person
httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{httpd.server_address[1]}/api/stream?user={ACTOR}&alerts=0"
got: list[str] = []


def listen():
    with urllib.request.urlopen(url, timeout=10) as r:
        got.append(r.headers.get("Content-Type", ""))
        for raw in r:
            line = raw.decode("utf-8").rstrip("\n")
            got.append(line)
            if line.startswith("data:") and "approval_pending" in line:
                return


th = threading.Thread(target=listen, daemon=True)
th.start()
import time  # noqa: E402

for _ in range(50):
    if events._SUBS.get(ACTOR):
        break
    time.sleep(0.05)
events.publish("someone-else", U.ApprovalPendingEvent(approval_id="other-approval", title="not yours"))
events.publish(ACTOR, U.ApprovalPendingEvent(approval_id="appr-sse-1", title="Merge MR !8", tool="gitlab.merge_mr"))
th.join(5)
httpd.shutdown()
data = [json.loads(x[5:]) for x in got if x.startswith("data:")]
check("6. GET /api/stream is text/event-stream with typed events", got and got[0].startswith("text/event-stream")
      and any(x == "event: approval_pending" for x in got) and data and data[-1]["approval_id"] == "appr-sse-1")
check("6. another person's events never reach this stream", not any(d.get("approval_id") == "other-approval" for d in data))
re_q = events.subscribe(ACTOR, last_event_id=1)
check("6. reconnect with Last-Event-ID replays what was missed", not re_q.empty())
events.unsubscribe(ACTOR, re_q)
try:
    events.publish(ACTOR, {"event": "approval_pending", "approval_id": "x", "audio_url": "https://example.test/a.mp3"})
    check("6. events refuse unknown fields (no audio)", False)
except Exception:
    check("6. events refuse unknown fields (no audio)", True)

# ---------------------------------------------------------------- 7. Teams cards from the same blocks
all_turns = [t1, t2, t3, tt, tg, tg2, tw, ts, ta, tq]
cards = [c for t in all_turns for c in teams_adapter.cards_for(t, OID)]
check("7. every block maps to an Adaptive Card 1.5", cards and all(c["type"] == "AdaptiveCard" and c["version"] == "1.5" for c in cards)
      and len(cards) >= sum(len(t["ui_blocks"]) for t in all_turns))
mcard = teams_adapter.card_for(md[0], OID)
check("7. the meeting card has RSVPs, the empty-agenda note and the join action", "Accepted" in json.dumps(mcard)
      and "No agenda or description" in json.dumps(mcard) and any(a.get("title") == "Join meeting" for a in mcard.get("actions", [])))
acard = teams_adapter.card_for(ad[0], OID)
check("7. the approval card starts at Inspect Diff, for the owner only", [a.get("title") for a in acard["actions"]][:1] == ["Inspect Diff"]
      and acard["refresh"]["userIds"] == [OID])
check("7. no jargon or audio anywhere", all(map(clean, all_turns)))

# ---------------------------------------------------------------- 8. sign-in returns only to an allowlisted app origin
from backend.connectors import ms_oauth  # noqa: E402

os.environ["FRONTEND_URL"], os.environ["COSMO_APP_ORIGINS"] = "http://localhost:3000", "http://localhost:1420, http://tauri.localhost"
check("8. sign-in returns to an allowlisted workspace origin", ms_oauth.return_base("http://localhost:1420/approvals?x=1") == "http://localhost:1420"
      and ms_oauth.return_base("http://tauri.localhost/") == "http://tauri.localhost")
check("8. never an open redirect (unknown origin, other scheme, look-alike host -> main UI)",
      {ms_oauth.return_base(u) for u in ("https://evil.example.test/", "javascript:alert(1)", "http://localhost:1420.evil.test/",
                                         "//evil.example.test", "", None)} == {"http://localhost:3000"})

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
