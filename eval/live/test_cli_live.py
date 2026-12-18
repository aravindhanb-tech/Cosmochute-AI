"""Live end-to-end tests for the `cosmo` CLI and TUI against the real Cosmo HTTP server.

The backend is eval/live/backend_harness.py: the production server, strict sign-in, Cedar + OpenFGA checks, the
LangGraph kernel, durable approvals and SSE, with no Docker and no model calls (only outside services are synthetic).
`cosmo` runs as a real subprocess, the session goes to the real OS keyring (a throwaway service name, removed at the
end), sign-in goes through the real loopback listener, and the TUI is driven with Textual's Pilot.

Run: .venv/Scripts/python.exe eval/live/test_cli_live.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import jsonschema
import keyring

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: object, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail[:1500]}"), flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- the real backend
LOGIN_PORT = free_port()
SERVICE = f"cosmo-cli-test-{uuid.uuid4().hex[:8]}"
HOME = Path(tempfile.mkdtemp(prefix="cosmo-cli-home-"))
backend = subprocess.Popen([PY, str(ROOT / "eval/live/backend_harness.py")], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                           env={**os.environ, "PYTHONUNBUFFERED": "1", "COSMO_LIVE_SESSIONS": "6", "FRONTEND_URL": "http://localhost:3000",
                                "COSMO_APP_ORIGINS": f"http://127.0.0.1:{LOGIN_PORT}"})
COMMITS: list[dict] = []
ready: dict = {}
got_ready = threading.Event()


def pump() -> None:
    for line in backend.stdout:  # type: ignore[union-attr]
        if line.startswith("READY "):
            ready.update(json.loads(line[6:]))
            got_ready.set()
        elif line.startswith("COMMIT "):
            COMMITS.append(json.loads(line[7:]))


threading.Thread(target=pump, daemon=True).start()
if not got_ready.wait(180):
    print("backend did not start")
    backend.kill()
    sys.exit(1)
API = f"http://127.0.0.1:{ready['port']}"
CODES = list(ready["ms_codes"])
ENV = {**os.environ, "COSMO_API_URL": API, "COSMO_KEYRING_SERVICE": SERVICE, "COSMO_CLI_HOME": str(HOME),
       "COSMO_CLI_LOGIN_PORT": str(LOGIN_PORT), "COLUMNS": "160", "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"}
os.environ.update({k: ENV[k] for k in ("COSMO_API_URL", "COSMO_KEYRING_SERVICE", "COSMO_CLI_HOME", "COSMO_CLI_LOGIN_PORT")})
OUTPUTS: list[str] = []


def cosmo(*args: str, stdin: str | None = None, timeout: float = 180) -> subprocess.CompletedProcess:
    r = subprocess.run([PY, "-m", "cosmo_cli", *args], cwd=ROOT, env=ENV, input=stdin, capture_output=True, text=True,
                       encoding="utf-8", timeout=timeout)
    OUTPUTS.append(r.stdout + r.stderr)
    return r


SCHEMA = json.loads((ROOT / "schemas/ui_blocks.schema.json").read_text(encoding="utf-8"))
TURN_SCHEMA = {"$defs": SCHEMA["$defs"], **SCHEMA["$defs"]["TurnResponse"]}

try:
    # ------------------------------------------------------------ 1. signed out: nothing works
    r = cosmo("whoami")
    check("1. signed out: whoami says to sign in (exit 2)", r.returncode == 2 and "cosmo login" in r.stderr, r.stderr)
    r = cosmo("brief")
    check("1. signed out: brief refuses before calling Cosmo", r.returncode == 2, r.stdout + r.stderr)

    # ------------------------------------------------------------ 2. sign-in through the real loopback listener
    # (a) Microsoft isn't configured on this backend: its own error redirect comes back to our loopback, which proves
    #     the return address is allowlisted and the CLI reports the reason in words.
    p = subprocess.Popen([PY, "-m", "cosmo_cli", "login", "--no-browser", "--timeout", "60"], cwd=ROOT, env=ENV, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8")
    url = ""
    for line in p.stdout:  # type: ignore[union-attr]
        if "/api/auth/microsoft/login" in line:
            url = line.strip()
            break
    check("2. login prints the backend sign-in link with this computer's loopback return address",
          url.startswith(f"{API}/api/auth/microsoft/login?return_to=") and
          urllib.parse.unquote(url.split("return_to=")[1]) == f"http://127.0.0.1:{LOGIN_PORT}/", url)
    try:
        urllib.request.urlopen(url, timeout=10).read()   # follows the backend's redirect to the loopback listener
    except Exception:
        pass
    out, errs = p.communicate(timeout=60)
    check("2. the backend's answer comes back to the CLI (allowlisted) and is shown in words", p.returncode == 1 and "not configured" in errs, errs)
    OUTPUTS.append(out + errs)

    # (b) a completed Microsoft sign-in: the backend redirects to the loopback with a one-time code
    p = subprocess.Popen([PY, "-m", "cosmo_cli", "login", "--no-browser", "--timeout", "60"], cwd=ROOT, env=ENV, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8")
    for line in p.stdout:  # type: ignore[union-attr]
        if "/api/auth/microsoft/login" in line:
            break
    page = urllib.request.urlopen(f"http://127.0.0.1:{LOGIN_PORT}/?ms_code={urllib.parse.quote(CODES[0])}", timeout=10).read().decode()
    out, errs = p.communicate(timeout=60)
    OUTPUTS.append(out + errs)
    check("2. sign-in completes and the browser tab says so", p.returncode == 0 and "Signed in as" in (out or "") + "" and "Signed in to Cosmo" in page,
          out + errs)
    parts = keyring.get_password(SERVICE, "session.parts")
    stored = "".join(keyring.get_password(SERVICE, f"session.{i}") or "" for i in range(int(parts or 0)))
    token = json.loads(stored)["token"] if stored else ""
    check("2. the session is in the OS keyring", bool(token), str(keyring.get_keyring()))
    on_disk = "".join(f.read_text(encoding="utf-8", errors="ignore") for f in HOME.rglob("*") if f.is_file())
    check("2. and nowhere on disk in plain text", token and token not in on_disk, on_disk[:300])
    r = cosmo("whoami")
    check("2. whoami shows the signed-in person", r.returncode == 0 and "Live Tester" in r.stdout, r.stdout + r.stderr)
    r = cosmo("login", "--code", CODES[0])
    check("2. a one-time code can't be used twice", r.returncode == 1 and "invalid or expired" in r.stderr, r.stderr)

    # ------------------------------------------------------------ 3. brief, then the follow-up about the meeting
    r = cosmo("brief")
    check("3. brief: today's meeting and the approval count, no Sources",
          r.returncode == 0 and "Propulsion Readiness Review" in r.stdout and "0 pending approvals" in r.stdout and "Sources" not in r.stdout,
          r.stdout + r.stderr)
    check("3. brief: the tools that ran are shown", "calendar.meetings" in r.stdout and "approvals.pending" in r.stdout, r.stdout)
    r = cosmo("ask", "what about the meeting explain to me ?")
    o = r.stdout
    check("3. 'what about the meeting' continues the conversation and shows Meeting Details",
          r.returncode == 0 and "Meeting Details" in o and "calendar.get_meeting_details" in o, o + r.stderr)
    check("3. Meeting Details: organizer email, recurrence, every RSVP, the no-agenda note",
          all(x in o for x in ("jamie@example.test", "Weekly on Wed (every 2 weeks)", "Accepted", "Declined", "Tentative", "No agenda"))
          and "Sources" not in o, o)

    # ------------------------------------------------------------ 4. --json is the schema-valid TurnResponse; Sources only for documents
    r = cosmo("ask", "--new", "--json", "In SharePoint, what does the EX-PRP-002 propulsion spec say about valve response?")
    try:
        t = json.loads(r.stdout)
        jsonschema.validate(t, TURN_SCHEMA)
        ok = True
    except Exception as e:  # noqa: BLE001
        t, ok = {}, False
        print("     ", e)
    check("4. --json prints a TurnResponse that validates against schemas/ui_blocks.schema.json", ok, r.stdout[:500] + r.stderr)
    check("4. a document answer carries its real Source", [s["title"] for s in t.get("sources", [])] == ["EX-PRP-002 Propulsion Spec.pdf"], str(t.get("sources")))
    r = cosmo("ask", "--new", "In SharePoint, what does the EX-PRP-002 propulsion spec say about valve response?")
    check("4. and the terminal view shows the excerpt, table and Sources",
          all(x in r.stdout for x in ("Valve response shall be under 40 ms.", "Response (ms)", "Sources", "Rev C", "SharePoint")), r.stdout)
    for q, marker in (("show my recent Teams messages", "Hot-fire test moved to Friday"), ("list open GitLab merge requests", "!42"),
                      ("what changed recently in WayPoint requirements", "EX-PRP-011")):
        r = cosmo("ask", "--new", q)
        check(f"4. '{q}' renders its block with no Sources", r.returncode == 0 and marker in r.stdout and "Sources" not in r.stdout, r.stdout + r.stderr)

    # ------------------------------------------------------------ 5. approvals: Inspect Diff -> confirm -> Approve & Commit, once
    r = cosmo("ask", "--new", "merge GitLab MR !42")
    check("5. staging a merge shows it waiting for review; nothing is sent", "Needs your approval" in r.stdout and not COMMITS, r.stdout + r.stderr)
    r = cosmo("approvals", "--json")
    rows = json.loads(r.stdout) if r.returncode == 0 else []
    aid = next((x["approval_id"] for x in rows if x["tool"] == "gitlab.merge_mr"), "")
    r2 = cosmo("approvals")
    check("5. cosmo approvals lists it", bool(aid) and aid in r2.stdout and "Merge MR !42" in r2.stdout, r2.stdout + r2.stderr)
    r = cosmo("approvals", "review", aid, stdin="n\n")
    check("5. review shows the exact diff first; answering no sends nothing",
          "Inspect Diff" in r.stdout and "merge !42" in r.stdout and "Not approved" in r.stdout and not COMMITS, r.stdout + r.stderr)
    r = cosmo("approvals", "review", aid, stdin="")
    check("5. no answer at the prompt (piped, EOF) also sends nothing", "Not approved" in r.stdout and not COMMITS, r.stdout + r.stderr)
    r = cosmo("approvals", "review", aid, stdin="y\n")
    time.sleep(0.5)
    check("5. confirming makes the change exactly once", r.returncode == 0 and "The change was made" in r.stdout
          and COMMITS == [{"tool": "gitlab.merge_mr", "number": 42}], r.stdout + r.stderr + str(COMMITS))
    r = cosmo("approvals", "review", aid, stdin="y\n")
    time.sleep(0.3)
    check("5. reviewing it again can't make it twice", r.returncode == 1 and len(COMMITS) == 1, r.stdout + r.stderr)
    cosmo("ask", "--new", "merge GitLab MR !43")
    rows = json.loads(cosmo("approvals", "--json").stdout)
    aid43 = next((x["approval_id"] for x in rows if "!43" in (x.get("title") or "")), "")
    r = cosmo("approvals", "dismiss", aid43)
    check("5. dismiss sends nothing", r.returncode == 0 and "Nothing was sent" in r.stdout and len(COMMITS) == 1
          and "No pending approvals" in cosmo("approvals").stdout, r.stdout + r.stderr)

    # ------------------------------------------------------------ 6. the TUI, driven like a person would (Textual Pilot)
    from cosmo_cli import auth as cli_auth
    from cosmo_cli.api import Client
    from cosmo_cli.tui import CosmoTUI, plain

    async def drive() -> dict:
        res: dict = {}
        app = CosmoTUI(Client(API, cli_auth.load()), alerts=False)
        async with app.run_test(size=(180, 50)) as pilot:
            async def settle(cond, secs: float = 30) -> bool:
                end = time.monotonic() + secs
                while time.monotonic() < end:
                    await pilot.pause(0.1)
                    if cond():
                        return True
                return False

            def log_text() -> str:
                return app.transcript()

            def review_text() -> str:
                return plain(app.review_shown) if app.review_shown is not None else ""

            await pilot.press("ctrl+b")
            res["brief"] = await settle(lambda: "Propulsion Readiness Review" in log_text())
            app.query_one("#prompt").value = "what about the meeting explain to me ?"
            await pilot.press("enter")
            res["meeting"] = await settle(lambda: "jamie@example.test" in log_text())
            app.query_one("#prompt").value = "merge GitLab MR !44"
            await pilot.press("enter")
            res["staged"] = await settle(lambda: any("!44" in (r.get("title") or "") for r in app.rows))
            res["live_toast"] = await settle(lambda: any("Waiting for your review" in (n.title or "") for n in app._notifications))
            res["no_commit_yet"] = len(COMMITS) == 1
            res["commit_hidden_before_inspect"] = "hidden" in app.query_one("#commit").classes
            await pilot.click("#inspect")
            res["diff"] = await settle(lambda: app.inspected is not None and "merge !44" in review_text())
            await pilot.click("#commit")
            res["committed"] = await settle(lambda: len(COMMITS) == 2 and "The change was made" in review_text())
            res["cleared"] = await settle(lambda: not app.rows)
            res["text"] = log_text()
        return res

    tr = asyncio.run(drive())
    check("6. TUI: Ctrl+B brief, then the meeting follow-up with full details", tr.get("brief") and tr.get("meeting"), str(tr)[:400])
    check("6. TUI: a staged change appears in the approvals pane and as a live toast", tr.get("staged") and tr.get("live_toast")
          and tr.get("no_commit_yet"), str(tr)[:400])
    check("6. TUI: Approve & Commit is offered only after Inspect Diff, and commits once",
          tr.get("commit_hidden_before_inspect") and tr.get("diff") and tr.get("committed") and tr.get("cleared")
          and COMMITS[-1] == {"tool": "gitlab.merge_mr", "number": 44}, str(tr)[:400] + str(COMMITS))

    # ------------------------------------------------------------ 7. plain words, no audio, sign-out
    joined = "\n".join(OUTPUTS) + tr.get("text", "")
    check("7. no internal jargon in anything the CLI or TUI printed", not re.search(r"\bgate(d|s)?\b", joined, re.I),
          (re.search(r".{60}\bgate(d|s)?\b.{60}", joined, re.I) or [""])[0])
    r = cosmo("logout")
    check("7. logout clears the keyring", r.returncode == 0 and keyring.get_password(SERVICE, "session.parts") is None
          and cosmo("whoami").returncode == 2, r.stdout + r.stderr)
    req = urllib.request.Request(f"{API}/api/aios/approvals", headers={"Authorization": f"Bearer {token}"})
    try:
        urllib.request.urlopen(req, timeout=10)
        status = 200
    except urllib.error.HTTPError as e:
        status = e.code
    check("7. and the old token no longer works on the server", status in (401, 403), str(status))
finally:
    try:
        from cosmo_cli import auth as _a

        _a.clear()
    except Exception:  # noqa: BLE001
        pass
    if backend.stdin:
        backend.stdin.close()
    try:
        backend.wait(10)
    except subprocess.TimeoutExpired:
        backend.kill()

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
