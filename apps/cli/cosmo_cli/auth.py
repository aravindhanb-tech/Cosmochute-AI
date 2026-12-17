"""Sign-in and the session in the OS keyring (Windows Credential Manager, macOS Keychain, Secret Service).

`cosmo login` sends you to Microsoft through the Cosmo backend. The backend runs the Entra ID PKCE flow, keeps the
Microsoft tokens sealed on the server, and redirects to a loopback address on this computer with a one-time code,
which is exchanged for a Cosmo session. The session is never written to disk in plain text."""

from __future__ import annotations

import base64
import http.server
import json
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from typing import Callable

import keyring
import keyring.errors

from cosmo_cli import config

_PART = 1000      # Windows limits one credential to 2560 bytes (UTF-16): store the session in parts
_MAX_PARTS = 32


@dataclass
class Session:
    token: str
    expires_at: int
    user: dict

    @property
    def expired(self) -> bool:
        return bool(self.expires_at) and self.expires_at <= time.time()

    @property
    def name(self) -> str:
        return str(self.user.get("name") or self.user.get("user_id") or "signed in")


def token_expiry(token: str) -> int:
    """Read `exp` from a Cosmo session token (the server verifies the signature; this is only for display/expiry)."""
    try:
        b64 = token.split(".", 1)[0]
        return int(json.loads(base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))).get("exp") or 0)
    except (ValueError, TypeError):
        return 0


# ---------------------------------------------------------------- keyring store

def _get(name: str) -> str | None:
    return keyring.get_password(config.keyring_service(), name)


def _delete(name: str) -> None:
    try:
        keyring.delete_password(config.keyring_service(), name)
    except keyring.errors.PasswordDeleteError:
        pass


def clear() -> None:
    try:
        n = int(_get("session.parts") or 0)
    except ValueError:
        n = 0
    for i in range(min(n, _MAX_PARTS)):
        _delete(f"session.{i}")
    _delete("session.parts")


def save(s: Session) -> None:
    raw = json.dumps({"token": s.token, "expires_at": s.expires_at, "user": s.user})
    parts = [raw[i:i + _PART] for i in range(0, len(raw), _PART)]
    if not parts or len(parts) > _MAX_PARTS:
        raise RuntimeError("The session is too large to keep in the keyring.")
    clear()
    for i, p in enumerate(parts):
        keyring.set_password(config.keyring_service(), f"session.{i}", p)
    keyring.set_password(config.keyring_service(), "session.parts", str(len(parts)))


def load() -> Session | None:
    try:
        n = int(_get("session.parts") or 0)
    except ValueError:
        return None
    if not 0 < n <= _MAX_PARTS:
        return None
    chunks = [_get(f"session.{i}") for i in range(n)]
    if any(c is None for c in chunks):
        return None
    try:
        d = json.loads("".join(chunks))  # type: ignore[arg-type]
        s = Session(str(d["token"]), int(d.get("expires_at") or 0), dict(d.get("user") or {}))
    except (ValueError, KeyError, TypeError):
        return None
    if s.expired:
        clear()
        return None
    return s


# ---------------------------------------------------------------- loopback sign-in

_DONE_PAGE = (b"<!doctype html><meta charset=utf-8><title>Cosmo</title><body style='font:16px system-ui;margin:3em'>"
              b"<h2>%s</h2><p>You can close this tab and return to the terminal.</p>")


def wait_for_code(port: int, timeout_s: float, on_ready: Callable[[str], None]) -> str:
    """Serve one request on 127.0.0.1:<port> and return the `ms_code` the backend redirected with."""
    box: dict[str, str] = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "ms_code" in q:
                box["code"] = q["ms_code"][0]
            elif "ms_error" in q:
                box["error"] = q["ms_error"][0]
            else:
                self.send_response(404)
                self.end_headers()
                return
            ok = "code" in box
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_DONE_PAGE % (b"Signed in to Cosmo." if ok else b"Sign-in did not complete."))

        def log_message(self, *a: object) -> None:
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port), H)
    srv.timeout = 0.5
    on_ready(f"http://127.0.0.1:{srv.server_address[1]}/")
    deadline = time.monotonic() + timeout_s
    try:
        while not box and time.monotonic() < deadline:
            srv.handle_request()
    finally:
        srv.server_close()
    if "error" in box:
        raise PermissionError(box["error"])
    if "code" not in box:
        raise TimeoutError("Sign-in timed out. Run `cosmo login` again.")
    return box["code"]


def browser_login(api: str, port: int, timeout_s: float, open_browser: bool, show: Callable[[str], None]) -> str:
    """Open Microsoft sign-in and wait for the loopback redirect. Returns the one-time code."""
    def ready(return_to: str) -> None:
        url = f"{api}/api/auth/microsoft/login?return_to={urllib.parse.quote(return_to, safe='')}"
        show(url)
        if open_browser:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

    return wait_for_code(port, timeout_s, ready)
