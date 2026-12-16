"""Per-user WayPoint sign-in against a fake local WayPoint (synthetic users/projects, example.test only).
Checks: wrong password refused; password never stored; projects/requirements come from the user's own account;
expired access token is refreshed with the refresh cookie; revoked session asks to sign in again; sign-out.
Run: python eval/test_waypoint_session.py"""

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="wp-session-"))

SECRET = "s" * 40
STATE = {"valid_access": {"acc-1"}, "refresh_ok": True, "logins": 0, "logout": 0, "nonces": set(), "exchanges": 0}


def verify(assertion):
    import base64, hashlib, hmac, time
    body, sig = assertion.split(".", 1)
    if not hmac.compare_digest(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).hexdigest(), sig):
        return None
    c = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    now = int(time.time())
    if c["iss"] != "cosmo" or c["aud"] != "waypoint-exchange" or not (c["iat"] - 5 <= now <= c["exp"]) or c["nonce"] in STATE["nonces"]:
        return None
    STATE["nonces"].add(c["nonce"])
    return c
PROJECTS = [{"id": "p-1", "name": "Synthetic Rover", "description": "test"}]
REQS = {"p-1": [{"req_id": "TST-PWR-001", "title": "Battery capacity", "shall_statement": "The rover shall carry 240 Wh.",
                 "verification_status": "Verified", "children": [{"req_id": "TST-PWR-002", "title": "Child", "children": []}]}]}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, cookie=None):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        if cookie:
            self.send_header("Set-Cookie", f"refresh_token={cookie}; HttpOnly; Path=/auth; SameSite=Strict")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authed(self):
        return self.headers.get("Authorization", "").removeprefix("Bearer ") in STATE["valid_access"]

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/auth/login":
            STATE["logins"] += 1
            if body == {"email": "pat@example.test", "password": "right-pass"}:
                return self._send(200, {"access_token": "acc-1"}, cookie="ref-1")
            return self._send(401, {"detail": "Invalid credentials"})
        if self.path == "/auth/exchange":
            STATE["exchanges"] += 1
            c = verify(body.get("assertion", ""))
            if not c:
                return self._send(401, {"detail": "Invalid assertion"})
            if "pat@example.test" not in c["emails"]:
                return self._send(403, {"detail": "No active WayPoint account"})
            return self._send(200, {"access_token": "acc-1"}, cookie="ref-1")
        if self.path == "/auth/refresh":
            if STATE["refresh_ok"] and "refresh_token=ref-1" in (self.headers.get("Cookie") or ""):
                STATE["valid_access"].add("acc-2")
                return self._send(200, {"access_token": "acc-2"}, cookie="ref-1")
            return self._send(401, {"detail": "expired"})
        if self.path == "/auth/logout":
            STATE["logout"] += 1
            return self._send(200, {"ok": True})
        self._send(404, {})

    def do_GET(self):
        if not self._authed():
            return self._send(401, {"detail": "Not authenticated"})
        if self.path == "/auth/me":
            return self._send(200, {"id": "u-1", "email": "pat@example.test", "full_name": "Pat Example", "role": "engineer"})
        if self.path == "/projects":
            return self._send(200, PROJECTS)
        if self.path.startswith("/projects/") and self.path.endswith("/requirements"):
            return self._send(200, REQS.get(self.path.split("/")[2], []))
        self._send(404, {})


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "wp", "WAYPOINT_API_BASE_URL": f"http://127.0.0.1:{srv.server_port}",
                   "WAYPOINT_SERVICE_TOKEN": "", "WAYPOINT_SERVICE_EMAIL": "", "WAYPOINT_SERVICE_PASSWORD": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "wp.db"
from backend.core import config  # noqa: E402

if hasattr(config, "_CONFIG"):
    config._CONFIG = None
if hasattr(config.get_config, "cache_clear"):
    config.get_config.cache_clear()

from backend.connectors import waypoint_client, waypoint_session as ws  # noqa: E402
from backend.aios import waypoint_tools, workflows  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ws._base = lambda: os.environ["WAYPOINT_API_BASE_URL"]       # the fake server, regardless of cached config
A = "actor-1"

try:
    ws.sign_in(A, "pat@example.test", "wrong")
    check("wrong password is refused", False)
except PermissionError as e:
    check("wrong password is refused", "didn't accept" in str(e))
check("refused sign-in leaves no session", not ws.connected(A))

st = ws.sign_in(A, "pat@example.test", "right-pass")
check("sign-in connects and reads the WayPoint profile", st["connected"] and st["name"] == "Pat Example")
check("password is not kept in the session", "right-pass" not in json.dumps(ws._SESSIONS, default=str))
check("refresh cookie captured from Set-Cookie", ws._SESSIONS[A]["refresh"] == "ref-1")


class Ctx:
    actor_id = A

    class principal:
        ids = ["user:x"]
        audit_id = "entra:test"


out = waypoint_tools.waypoint_projects(Ctx, {})
check("projects come from the user's own WayPoint account", [p["name"] for p in out["projects"]] == ["Synthetic Rover"]
      and out["projects"][0]["requirements"] == 2 and out["projects"][0]["verified"] == 1)
rec = waypoint_client.find_requirement_as_user(A, "tst-pwr-002")
check("nested requirement found as the user", rec and rec["req_id"] == "TST-PWR-002" and rec["waypoint_project_id"] == "p-1")

STATE["valid_access"].discard("acc-1")                       # access token expired
status, res = ws.api(A, "GET", "/projects")
check("expired access token is refreshed with the cookie", status == 200 and ws._SESSIONS[A]["token"] == "acc-2")

STATE["valid_access"].clear()
STATE["refresh_ok"] = False                                  # session revoked in WayPoint
try:
    ws.api(A, "GET", "/projects")
    check("revoked session asks to sign in again", False)
except ws.NotSignedIn as e:
    check("revoked session asks to sign in again", "Sign in to WayPoint again" in str(e) and not ws.connected(A))
try:
    waypoint_tools.waypoint_projects(Ctx, {})
    check("without a session the tool explains how to sign in", False)
except workflows.Skipped as e:
    check("without a session the tool explains how to sign in", "Sign in to WayPoint" in str(e))

STATE["valid_access"].add("acc-1")
STATE["refresh_ok"] = True
ws.sign_in(A, "pat@example.test", "right-pass")
ws.sign_out(A)
check("sign-out ends the session in Cosmo and WayPoint", not ws.connected(A) and STATE["logout"] == 1)

# ---- automatic connect from the Microsoft sign-in (the bridge)
ws._exchange_secret = lambda: SECRET
ws._ms_emails = lambda actor: {"ms-ok": ["pat@example.test", "pat@example.onmicrosoft.test"],
                               "ms-other": ["sam@example.test"]}.get(actor, [])
check("bridge: connects automatically from the Microsoft emails", ws.connected("ms-ok") and ws.status_for("ms-ok")["automatic"])
check("bridge: projects readable with no manual sign-in", ws.api("ms-ok", "GET", "/projects")[0] == 200)
check("bridge: no matching WayPoint account -> not connected, plain reason",
      not ws.connected("ms-other") and "no active WayPoint account" in ws.status_for("ms-other")["auto_error"])
n = STATE["exchanges"]
ws.connected("ms-other")
check("bridge: a failed connect is not retried on every call", STATE["exchanges"] == n)
check("bridge: not signed in to Microsoft -> no attempt", not ws.connected("nobody") and STATE["exchanges"] == n)
a = ws.assertion(["pat@example.test"], SECRET)
check("bridge: a replayed assertion is refused", verify(a) is not None and verify(a) is None)
check("bridge: an assertion signed with another secret is refused", verify(ws.assertion(["pat@example.test"], "x" * 40)) is None)
check("bridge: an expired assertion is refused", verify(ws.assertion(["pat@example.test"], SECRET, now=1_000_000)) is None)
ws.sign_out("ms-ok")
check("bridge: after sign-out it stays signed out", not ws.connected("ms-ok"))
ws._exchange_secret = lambda: ""
check("bridge: off when no secret is configured", not ws.connected("ms-other2") and not ws.status_for("ms-other2")["auto_available"])

srv.shutdown()
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
