"""Switching apps in the middle of one chat: Teams -> WayPoint -> follow-ups on WayPoint -> back to Teams. Every
turn is routed afresh, answers come from that turn's own tool results, and session state follows the app now in
use. Synthetic data (example.test), stubbed connectors, throw-away database, no network.
Run: python eval/test_source_switch.py"""

import dataclasses
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="source-switch-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "switch", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "off",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test", "GITHUB_TOKEN": "", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "CLOUD_BEDROCK_ENABLED": "false"})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "switch.db"

from backend.aios import capabilities, gate, identity, router, session_state  # noqa: E402
from backend.aios.cosmo_native import policy  # noqa: E402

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
capabilities._microsoft = lambda a: {"teams.chats", "teams.messages", "teams.mentions", "calendar.meetings"}
capabilities._waypoint = lambda: {"waypoint.projects", "waypoint.search", "waypoint.requirement", "waypoint.change_requests", "waypoint.recent"}
capabilities._CACHE.clear()

CALLS = []
REQS = [{"req_id": "EX-THM-001", "title": "Radiator heat rejection", "project": "Example Rover", "verification": "open",
         "shall": "The radiator shall reject 120 W.", "updated_at": "2026-12-10T10:00:00Z"},
        {"req_id": "EX-PWR-004", "title": "Battery depth of discharge", "project": "Example Rover", "verification": "open",
         "shall": "Depth of discharge shall stay below 60 percent.", "updated_at": "2026-12-15T09:00:00Z"}]
CRS = [{"crn_id": "CRN-0007", "requirement_id": "EX-THM-001", "change_type": "Deviation", "reason": "Radiator area reduced",
        "project": "Example Rover", "created_at": "2026-12-14T08:00:00Z", "product": ""}]


def stub(name, fn):
    def h(ctx, args):
        CALLS.append((name, dict(args)))
        return fn(args)
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=h)


stub("teams.chats", lambda a: {"query": a.get("name", ""), "kind": "", "total": 1, "groups": 1, "all_chats": 1, "posts_requested": True,
                               "chats": [{"ref": "c1", "name": "Rover Ops", "topic": "Rover Ops", "kind": "group", "member_count": 3,
                                          "members": [{"name": "Avery Example"}, {"name": "Riley Example"}, {"name": "Me"}],
                                          "last": {"from": "Riley Example", "when": "2026-12-16T08:00:00Z", "snippet": "Wheel test moved"},
                                          "web_url": ""}],
                               "posts": [{"from": "Riley Example", "when": "2026-12-16T08:00:00Z", "where": "Rover Ops",
                                          "snippet": "Wheel test moved to Friday", "you": False}], "missing": [], "errors": []})
stub("teams.messages", lambda a: {"messages": [{"ref": "m1", "from": "Riley Example", "where": "Rover Ops", "kind": "chat",
                                                "when": "2026-12-16T08:00:00Z", "snippet": "Wheel test moved to Friday", "web_url": ""}],
                                  "window": "last 7 days", "missing": [], "errors": []})
stub("waypoint.recent", lambda a: {"requirements": sorted(REQS, key=lambda r: r["updated_at"], reverse=True), "change_requests": CRS,
                                   "total_requirements": 2, "project": "", "recent": True, "query": "", "unverified": False})
stub("waypoint.search", lambda a: {"query": a.get("query", ""), "requirements": sorted(REQS, key=lambda r: r["updated_at"], reverse=True)
                                   if a.get("recent") else REQS, "total": 2, "project": "", "unverified": bool(a.get("unverified")),
                                   "recent": bool(a.get("recent"))})
stub("waypoint.change_requests", lambda a: {"change_requests": CRS, "total": 1, "projects_checked": 1, "project": "", "errors": []})
stub("waypoint.requirement", lambda a: {"requirement": {"req_id": a.get("req_id"), "title": next(r["title"] for r in REQS
                                                                                                if r["req_id"] == a.get("req_id")),
                                                        "shall_statement": "As written in WayPoint.", "compliance_status": "open"}})

present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731
SID = "conv-switch"


def chat(msg):
    n = len(CALLS)
    r = router.handle({"user": ACTOR, "message": msg, "tool_scope": "all", "session_id": SID}, present, legacy)
    return r, CALLS[n:]


def state():
    return session_state.load(session_state.key_for(PR, {"session_id": SID}))


GENERIC = "I can help with your meetings"
r1, c1 = chat("did anyone post in the Rover Ops chat?")
check("turn 1 (Teams): Teams read", [t for t, _ in c1] == ["teams.chats"] and "Wheel test moved" in r1["answer"])
check("state: Teams is the active app", state().get("active_source") == "teams")

r2, c2 = chat("what about in waypoint?")
check("turn 2 (switch): WayPoint read fresh, nothing from Teams re-run", [t for t, _ in c2] == ["waypoint.recent"])
check("turn 2: answer grounded in WayPoint results", "EX-PWR-004" in r2["answer"] and "CRN-0007" in r2["answer"])
check("turn 2: not the Teams answer again, not a greeting", "Wheel test" not in r2["answer"] and "Rover Ops" not in r2["answer"]
      and GENERIC not in r2["answer"] and r2["answer"] != r1["answer"])
st = state()
check("state: WayPoint is now the active app, Teams focus dropped", st.get("active_source") == "waypoint"
      and all(e["kind"] != "group" for e in session_state.focus(st)))

r3, c3 = chat("which requirements are not verified?")
check("turn 3: WayPoint requirement search", [t for t, _ in c3] == ["waypoint.search"] and c3[0][1].get("unverified"))
r4, c4 = chat("and the latest ones?")
check("turn 4 (follow-up): same WayPoint search, newest first", [t for t, _ in c4] == ["waypoint.search"]
      and c4[0][1].get("recent") and c4[0][1].get("unverified"))
check("turn 4: no stale Teams clarification", "Rover Ops" not in r4["answer"] and "Do you mean" not in r4["answer"]
      and "newest first" in r4["answer"])
r5, c5 = chat("tell me about the second one")
check("turn 5 (follow-up on the current app): opens the WayPoint requirement",
      c5 and c5[0][0] == "waypoint.requirement" and c5[0][1]["req_id"] in ("EX-THM-001", "EX-PWR-004"))
r6, c6 = chat("any open change requests?")
check("turn 6: change requests come from WayPoint, not document search",
      [t for t, _ in c6] == ["waypoint.change_requests"] and "CRN-0007" in r6["answer"] and r6.get("route") != "documents")

r7, c7 = chat("who messaged me in teams?")
check("turn 7 (back to Teams): Teams read", c7 and c7[0][0] == "teams.messages" and state().get("active_source") == "teams")
r8, c8 = chat("and in waypoint?")
check("turn 8 (switch again): WayPoint read fresh again", [t for t, _ in c8] == ["waypoint.recent"] and "Riley" not in r8["answer"])

answers = [r["answer"] for r in (r1, r2, r3, r4, r5, r6, r7, r8)]
check("every turn: answered from its own tool call (no replayed answer)", all(c for c in (c1, c2, c3, c4, c5, c6, c7, c8))
      and len(set(answers[:7])) == 7)
check("every turn: no document Sources for live lookups", not any(r.get("sources") for r in (r1, r2, r3, r4, r5, r6, r7, r8)))
check("every turn: no internal jargon", not any("gate" in a.lower() for a in answers))

d = policy.decide("what about in waypoint?", state(), ["waypoint.recent", "teams.chats", "index.answer"], "all")
check("Cosmo model path: switch routed to WayPoint too", d["calls"] == [("waypoint.recent", {})])
SID = "conv-switch-2"
chat("which requirements are not verified?")
d = policy.decide("tell me about the second one", state(), ["waypoint.requirement", "waypoint.search", "teams.chats"], "all")
check("Cosmo model path: 'the second one' opens the item from the current app",
      d["calls"] and d["calls"][0][0] == "waypoint.requirement")

# ---------------------------------------------------------------- short follow-ups stay on the app in use
capabilities._microsoft = lambda a: {"teams.chats", "teams.messages", "teams.mentions", "calendar.meetings", "sharepoint.ask",
                                     "sharepoint.brief"}
capabilities._CACHE.clear()
stub("sharepoint.ask", lambda a: {"question": a.get("question", ""), "query": "cos power", "list": False, "status": "answered",
                                  "document": {"name": "EX-COS-001 Concept of Operations.pdf", "web_url": "", "cite": "m365:d:i1",
                                               "location": "Example site", "type": "PDF"}, "matched": True, "focus": ["power"],
                                  "points": [{"n": 1, "text": "The lander runs on solar power by day.", "section": "Page 1"}],
                                  "citations": [], "files": [], "unreadable": []})
stub("index.answer", lambda a: {"ok": False, "answer": "", "citations": [], "dropped": [], "context_tokens": 0, "hits": []})
stub("sharepoint.brief", lambda a: {"document": {}, "points": [], "citations": []})
DOCS = ("sharepoint.ask", "sharepoint.brief", "index.answer", "documents.open_file")
SID = "conv-brief"
b1, k1 = chat("who messaged me in teams?")
check("brief turn 1: Teams answer", k1 and all(t == "teams.messages" for t, _ in k1) and "Riley Example" in b1["answer"])
for word in ("briefly", "summarize", "give me a short summary", "in short?", "tl;dr"):
    b2, k2 = chat(word)
    check(f"brief turn 2 '{word}': stays on Teams, no SharePoint or document lookup",
          [t for t, _ in k2] == ["teams.messages"] and not any(t in DOCS for t, _ in k2) and "Riley Example" in b2["answer"]
          and b2["answer"].startswith("**In short:**") and not b2.get("sources") and "gate" not in b2["answer"].lower()
          and "Which one do you mean" not in b2["answer"] and state().get("active_source") == "teams")
d = policy.decide("briefly", state(), ["teams.messages", "sharepoint.ask", "index.answer"], "all")
check("brief, Cosmo model path: stays on Teams", [c[0] for c in d["calls"]] == ["teams.messages"])
b3, k3 = chat("what does the COS pdf in SharePoint say about power?")
check("brief turn 3: naming SharePoint switches cleanly to the document", [t for t, _ in k3] == ["sharepoint.ask"]
      and "solar power" in b3["answer"] and "Riley" not in b3["answer"] and state().get("active_source") == "documents")
b4, k4 = chat("what about in waypoint?")
check("brief turn 4: naming WayPoint switches cleanly", [t for t, _ in k4] == ["waypoint.recent"] and "Riley" not in b4["answer"])
b5, k5 = chat("briefly")
check("brief turn 5: 'briefly' now stays on WayPoint", [t for t, _ in k5] == ["waypoint.recent"] and b5["answer"].startswith("**In short:**")
      and "EX-PWR-004" in b5["answer"])

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
