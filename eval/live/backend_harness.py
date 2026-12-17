"""A real Cosmo backend for live client tests: the production HTTP server (backend.server.Handler) on a local port, in
strict sign-in mode (DEV_MOCK_AUTH=false: HMAC session tokens, fail-closed), with the full stack in-process: routing,
LangGraph kernel, Cedar + OpenFGA checks, durable approvals, synthesizer, SSE.

Only the outside world is synthetic (example.test data, no network): Microsoft Graph, GitLab, WayPoint and SharePoint
content. A Microsoft sign-in is seeded the way the real callback leaves it (a sealed session and a one-time code), so
clients sign in through the real /api/auth/microsoft/exchange endpoint.

Prints one line `READY {"port": ..., "ms_codes": [...]}` and serves until stdin closes. Every committed change is
printed as `COMMIT {...}` so a test can count real side effects.
Run: python eval/live/backend_harness.py
"""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="cosmo-live-"))
os.environ.update({
    "DEV_MOCK_AUTH": "false", "SESSION_SECRET": secrets.token_hex(32), "MICROSOFT_TENANT_ID": "", "MICROSOFT_CLIENT_ID": "",
    "LOCAL_MODEL_ENDPOINT": "", "LOCAL_MODEL_ID": "", "COSMO_MEMORY_MODE": "off", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test",
    "COSMO_MODEL_PROVIDER": "none", "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "COSMO_LLM": "off",
    "GITLAB_TOKEN": "", "GITLAB_PROJECT": "", "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": "", "GITHUB_REPO": "",
    "AURORA_PG_DSN": "", "COSMO_CHECKPOINT_DSN": "", "COSMO_CHECKPOINT": "", "COSMO_KERNEL": "on", "BEDROCK_MODEL_ID": "",
    "BEDROCK_MODEL_ID_LIGHT": "", "BEDROCK_MODEL_ID_HEAVY": "", "COSMO_BEDROCK_MAX_TIER": "", "COSMO_LOCAL_MODEL_HOSTS": "",
    "COSMO_STREAM_ALERT_SECONDS": "0", "COSMO_TRACING": "off", "COSMO_POLICY_DB": str(TMP / "policy.db"),
})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "live.db"

from backend.aios import agent, capabilities, citations, gate, identity, m365_tools  # noqa: E402
from backend.connectors import ms_oauth  # noqa: E402

ACTOR, OID = "live-tester", str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[], profile={})
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
USER = {"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "team_space_label": "All", "groups": ["general"],
        "is_primary_role": True, "primary_interface": "chat", "entra_role": "member", "waypoint_role": "viewer"}
store.users = lambda: [USER]
store.user = lambda uid: dict(USER) if uid == ACTOR else (_ for _ in ()).throw(KeyError(uid))
capabilities._microsoft = lambda a: {"calendar.meetings", "calendar.meeting_detail", "calendar.get_meeting_details", "teams.messages",
                                     "teams.mentions", "sharepoint.ask", "sharepoint.brief"}
capabilities._github = lambda: set()
capabilities._gitlab = lambda: {"gitlab.list_mrs", "gitlab.mr_inspect", "gitlab.pipelines", "gitlab.list_issues", "gitlab.merge_mr"}
capabilities._waypoint = lambda: {"waypoint.recent", "waypoint.search", "waypoint.requirement", "waypoint.change_requests", "waypoint.projects"}
capabilities._CACHE.clear()

# ---------------------------------------------------------------- Microsoft Graph (synthetic calendar; real tool code)
TODAY = agent._today()
EVENT_ID = "AAMkADLiveExampleEvent01="
EVENT = {
    "id": EVENT_ID, "subject": "Propulsion Readiness Review", "isOrganizer": False, "isCancelled": False, "type": "singleInstance",
    "start": {"dateTime": f"{TODAY.isoformat()}T13:00:00.0000000", "timeZone": "UTC"},
    "end": {"dateTime": f"{TODAY.isoformat()}T14:00:00.0000000", "timeZone": "UTC"},
    "organizer": {"emailAddress": {"name": "Jamie Example", "address": "jamie@example.test"}},
    "attendees": [{"type": "required", "status": {"response": "accepted"}, "emailAddress": {"name": "Avery Example", "address": "avery@example.test"}},
                  {"type": "required", "status": {"response": "declined"}, "emailAddress": {"name": "Casey Example", "address": "casey@example.test"}},
                  {"type": "optional", "status": {"response": "tentativelyAccepted"}, "emailAddress": {"name": "Quinn Example", "address": "quinn@example.test"}}],
    "isOnlineMeeting": True, "onlineMeetingProvider": "teamsForBusiness",
    "onlineMeeting": {"joinUrl": "https://teams.example.test/l/meetup-join/propulsion"}, "webLink": "https://outlook.example.test/item/propulsion",
    "responseStatus": {"response": "accepted"}, "location": {"displayName": "Microsoft Teams Meeting"}, "bodyPreview": "",
    "body": {"contentType": "html", "content": "<div>________________________________</div><div>Microsoft Teams meeting</div>"},
    "recurrence": {"pattern": {"type": "weekly", "interval": 2, "daysOfWeek": ["wednesday"]}, "range": {"type": "noEnd"}},
    "showAs": "busy", "importance": "normal", "hasAttachments": False,
}


class FakeGraph(m365_tools.Perms):
    def graph(self, path, part):
        return dict(EVENT) if path.startswith(f"/me/events/{EVENT_ID}") else None

    def pages(self, path, part, max_pages=5):
        return [dict(EVENT)] if path.startswith("/me/calendarView") else []


m365_tools.Perms.load = classmethod(lambda cls, actor_id: FakeGraph(actor_id, ["Calendars.Read", "User.Read"], "live harness"))


def stub(name, fn):
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=lambda ctx, args: fn(args))


stub("teams.messages", lambda a: {"messages": [{"ref": "t1", "chat_id": "19:live-example@thread.v2", "from": "Riley Example",
                                                "where": "Propulsion Ops", "kind": "chat", "when": "2026-12-16T08:00:00Z",
                                                "snippet": "Hot-fire test moved to Friday", "web_url": ""}],
                                  "window": "last 7 days", "total": 1, "missing": [], "errors": []})
MR = {"provider": "gitlab", "number": 42, "title": "Throttle valve timing fix", "state": "open", "draft": False, "author": "avery",
      "head_ref": "fix/valve-timing", "base_ref": "main", "ci": "success", "merge_status": "mergeable",
      "html_url": "https://gitlab.example.test/propulsion/-/merge_requests/42"}
stub("gitlab.list_mrs", lambda a: {"items": [MR]})
stub("gitlab.mr_inspect", lambda a: {"mr": MR, "files": [{"filename": "valves/timing.py", "status": "modified", "additions": 9, "deletions": 2}],
                                     "pipelines": [{"id": 5150, "status": "success", "ref": "fix/valve-timing", "html_url": ""}], "body": "",
                                     "cross_check": {"ids": {"requirements": [], "change_requests": []}, "requirements": [], "specs": [],
                                                     "thread": [], "denied": []}})
stub("waypoint.recent", lambda a: {"requirements": [{"req_id": "EX-PRP-011", "title": "Valve response time", "project": "Example Lander",
                                                     "verification": "open", "updated_at": "2026-12-15T09:00:00Z"}],
                                   "change_requests": [], "total_requirements": 1, "project": "", "recent": True, "query": "", "unverified": False})
CITE = citations.Citation(1, "m365:d:live1", "EX-PRP-002 Propulsion Spec.pdf", "C", "Section 4.2", "Valve response shall be under 40 ms.")
stub("sharepoint.ask", lambda a: {"question": a.get("question", ""), "status": "answered", "list": False, "matched": True, "focus": ["valve"],
                                  "document": {"name": "EX-PRP-002 Propulsion Spec.pdf", "web_url": "", "cite": "m365:d:live1", "revision": "C"},
                                  "points": [{"n": 1, "text": "Valve response shall be under 40 ms.", "section": "Section 4.2"}],
                                  "tables": [{"page": 7, "columns": ["Valve", "Response (ms)"], "rows": [["Main", "32"], ["Pilot", "18"]]}],
                                  "citations": [CITE], "files": [], "unreadable": []})
stub("index.answer", lambda a: {"ok": False, "answer": "", "citations": [], "dropped": [], "context_tokens": 0, "hits": []})


def _commit(ctx, p):
    print("COMMIT " + json.dumps({"tool": "gitlab.merge_mr", "number": p.get("number")}), flush=True)
    return {"merged": True, "number": p.get("number")}


gate.REGISTRY["gitlab.merge_mr"] = dataclasses.replace(
    gate.REGISTRY["gitlab.merge_mr"],
    preview=lambda ctx, p: {"title": f"Merge MR !{p.get('number')}", "target": "example-group/propulsion",
                            "summary": [["Merge request", f"!{p.get('number')}"], ["Into", "main"]],
                            "diff": f"merge !{p.get('number')} (fix/valve-timing) into main"},
    commit=_commit)

# ---------------------------------------------------------------- speech-to-text (an outside engine): a fixed transcript
from backend.aios.voice import adapters  # noqa: E402

VOICE_TEXT = os.environ.get("COSMO_LIVE_VOICE_TEXT", "what's on my calendar today")
adapters.config = lambda: {"stt": "faster_whisper"}
adapters.transcribe = lambda audio_b64, mime="audio/webm": (
    {"text": VOICE_TEXT, "provider": "live-harness", "confidence": 1.0, "ms": 1.0} if len(audio_b64) > 32
    else (_ for _ in ()).throw(adapters.VoiceUnavailable("No audio was captured.")))

# ---------------------------------------------------------------- a Microsoft sign-in, as the real callback leaves it
def new_code() -> str:
    """A completed Microsoft sign-in, as the real callback leaves it: a sealed session plus a one-time code
    (dated ahead so it lasts the whole test run; it still works only once)."""
    msid, code = secrets.token_urlsafe(16), secrets.token_urlsafe(24)
    with ms_oauth._LOCK:
        ms_oauth._LOADED = True
        ms_oauth._SESSIONS[msid] = {
            "msid": msid, "role_id": ACTOR, "account_fp": "live-harness", "oid": OID, "entra_groups": [], "ms_email": "tester@example.test",
            "ms_name": "Live Tester", "tenant_id": "", "access_token": "synthetic", "refresh_token": "", "scopes": ["Calendars.Read"],
            "expires_at": time.time() + 3600, "signed_in_at": time.time(), "session_expires": time.time() + 3600,
        }
        ms_oauth._ONE_TIME[code] = {"msid": msid, "created": time.time() + 3600}
    return code


codes = [new_code() for _ in range(int(os.environ.get("COSMO_LIVE_SESSIONS", "3")))]

if os.environ.get("COSMO_LIVE_AUTO_SIGNIN") == "1":
    # "Sign in with Microsoft" goes through the real /api/auth/microsoft/login route; Microsoft's part is simulated by
    # redirecting straight back to the (allowlisted) app with a fresh one-time code.
    ms_oauth.build_login_redirect = lambda return_to=None: f"{ms_oauth.return_base(return_to)}/?ms_code={new_code()}"
    _status = ms_oauth.status
    ms_oauth.status = lambda: {**_status(), "configured": True}  # so sign-in pages offer the (simulated) Microsoft sign-in

from backend import server  # noqa: E402

httpd = server.ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("COSMO_LIVE_PORT", "0"))), server.Handler)
httpd.daemon_threads = True
threading.Thread(target=httpd.serve_forever, daemon=True).start()
print("READY " + json.dumps({"port": httpd.server_address[1], "ms_codes": codes, "event_id": EVENT_ID}), flush=True)
try:
    sys.stdin.read()            # serve until the test closes our stdin
finally:
    httpd.shutdown()
