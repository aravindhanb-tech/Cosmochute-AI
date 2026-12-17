"""Per-user WayPoint sign-in.

Automatic (preferred): when WAYPOINT_EXCHANGE_SECRET is set in both Cosmo and WayPoint, Cosmo signs a 60-second,
one-time assertion naming the emails of the user's verified Microsoft sign-in and WayPoint's POST /auth/exchange
returns a session for the active WayPoint user with that email: WayPoint connects like the other tools, no login box.

Manual (fallback): the user types their own WayPoint email and password once (Connect tools -> WayPoint). Cosmo forwards them to
WayPoint's own POST /auth/login and keeps only what WayPoint returns: a short-lived access token and the refresh
cookie. The password is never stored, logged or audited. Sessions live in server memory only, so a backend restart
means signing in to WayPoint again. Every WayPoint call made with a session runs with that user's own WayPoint
permissions (WayPoint itself decides which projects they see).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from typing import Any

from backend.core.config import get_config
from backend.core.store import append_audit

_LOCK = threading.Lock()
_SESSIONS: dict[str, dict[str, Any]] = {}
_ACCESS_TTL = 25 * 60          # WayPoint access tokens last 30 minutes
_AUTO_RETRY_S = 120            # after a failed automatic connect, wait before trying again
_auto_failed: dict[str, tuple[float, str]] = {}
log = logging.getLogger("cosmo.waypoint")


class NotSignedIn(Exception):
    pass


def _base() -> str:
    return get_config().waypoint_api_url.rstrip("/")


def _call(method: str, path: str, *, body: Any = None, token: str = "", cookie: str = "",
          timeout: float = 15.0, extra: dict[str, str] | None = None, raw_body: bytes | None = None,
          content_type: str = "") -> tuple[int, Any, str]:
    """-> (status, json body (raw bytes for a non-JSON response such as a file), refresh_token from Set-Cookie or '')."""
    data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(f"{_base()}{path}", data=data, method=method)
    req.add_header("Accept", "application/json, */*")
    if data is not None:
        req.add_header("Content-Type", content_type or "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if cookie:
        req.add_header("Cookie", f"refresh_token={cookie}")
    for k, v in (extra or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw, headers = r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        status, raw, headers = e.code, e.read(), e.headers
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {"detail": f"WayPoint is not reachable ({type(e).__name__})"}, ""
    refresh = ""
    for sc in headers.get_all("Set-Cookie") or []:
        c = SimpleCookie()
        try:
            c.load(sc)
        except Exception:
            continue
        if "refresh_token" in c:
            refresh = c["refresh_token"].value
    if status == 200 and "json" not in (headers.get("Content-Type") or "json").lower():
        return status, raw, refresh               # a file download
    try:
        parsed = json.loads(raw.decode() or "null")
    except ValueError:
        parsed = None
    return status, parsed, refresh


def sign_in(actor_id: str, email: str, password: str) -> dict[str, Any]:
    email = (email or "").strip()
    if not email or not password:
        raise ValueError("Enter your WayPoint email and password.")
    status, res, refresh = _call("POST", "/auth/login", body={"email": email, "password": password})
    password = ""                                   # not kept anywhere
    if status == 401:
        append_audit(actor_id, "waypoint", "connect_waypoint", "waypoint", "DENY", "WayPoint rejected the sign-in")
        raise PermissionError("WayPoint didn't accept that email and password.")
    if status != 200 or not isinstance(res, dict) or not res.get("access_token"):
        detail = (res or {}).get("detail") if isinstance(res, dict) else ""
        raise ConnectionError(f"WayPoint sign-in failed ({detail or f'HTTP {status}'}).")
    token = res["access_token"]
    s2, me, _ = _call("GET", "/auth/me", token=token)
    me = me if s2 == 200 and isinstance(me, dict) else {"email": email}
    _auto_failed.pop(actor_id, None)
    with _LOCK:
        _SESSIONS[actor_id] = {"token": token, "refresh": refresh, "expires": time.time() + _ACCESS_TTL,
                               "user": {k: me.get(k, "") for k in ("id", "email", "full_name", "role")},
                               "signed_in_at": time.time()}
    append_audit(actor_id, "waypoint", "connect_waypoint", "waypoint", "ALLOW", "signed in to WayPoint with own account")
    return status_for(actor_id)


def _exchange_secret() -> str:
    from backend.core.config import load_env

    load_env()
    return os.environ.get("WAYPOINT_EXCHANGE_SECRET", "").strip()


def assertion(emails: list[str], secret: str, now: int | None = None) -> str:
    now = int(now if now is not None else time.time())
    claims = {"iss": "cosmo", "aud": "waypoint-exchange", "emails": emails, "iat": now, "exp": now + 60,
              "nonce": secrets.token_urlsafe(18)}
    body = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).decode().rstrip("=")
    return f"{body}.{hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()}"


def _ms_emails(actor_id: str) -> list[str]:
    """Emails of the verified Microsoft sign-in (sign-in name and profile mail); [] when not signed in."""
    from backend.aios import identity

    try:
        p = identity.resolve_principal(actor_id)
    except Exception:
        return []
    return [e for e in dict.fromkeys([getattr(p, "mail", ""), p.upn]) if e and "@" in e]


def auto_connect(actor_id: str) -> bool:
    """Connect WayPoint from the Microsoft sign-in, when the bridge is configured. Never raises."""
    secret = _exchange_secret()
    if len(secret) < 32 or actor_id in _SESSIONS:
        return actor_id in _SESSIONS
    last = _auto_failed.get(actor_id)
    if last and time.time() - last[0] < _AUTO_RETRY_S:
        return False
    emails = _ms_emails(actor_id)
    if not emails:
        return False
    status, res, refresh = _call("POST", "/auth/exchange", body={"assertion": assertion(emails, secret)})
    if status != 200 or not isinstance(res, dict) or not res.get("access_token"):
        reason = {403: "no active WayPoint account uses your Microsoft email", 401: "WayPoint rejected Cosmo's sign-in",
                  404: "the WayPoint sign-in bridge is turned off", 0: "WayPoint is not reachable"}.get(status, f"HTTP {status}")
        _auto_failed[actor_id] = (time.time(), reason)
        log.info("WayPoint auto-connect failed: %s", reason)
        return False
    token = res["access_token"]
    s2, me, _ = _call("GET", "/auth/me", token=token)
    me = me if s2 == 200 and isinstance(me, dict) else {}
    with _LOCK:
        _SESSIONS[actor_id] = {"token": token, "refresh": refresh, "expires": time.time() + _ACCESS_TTL,
                               "user": {k: me.get(k, "") for k in ("id", "email", "full_name", "role")},
                               "signed_in_at": time.time(), "auto": True}
    _auto_failed.pop(actor_id, None)
    append_audit(actor_id, "waypoint", "connect_waypoint", "waypoint", "ALLOW", "connected automatically from Microsoft sign-in")
    return True


def sign_out(actor_id: str) -> dict[str, Any]:
    with _LOCK:
        s = _SESSIONS.pop(actor_id, None)
    if s:
        _auto_failed[actor_id] = (time.time() + 10 ** 9, "you signed out of WayPoint")   # stay out until signing in again
        _call("POST", "/auth/logout", token=s["token"], cookie=s.get("refresh", ""))
        append_audit(actor_id, "waypoint", "disconnect_waypoint", "waypoint", "ALLOW", "signed out of WayPoint")
    return status_for(actor_id)


def status_for(actor_id: str) -> dict[str, Any]:
    auto_connect(actor_id)
    s = _SESSIONS.get(actor_id)
    if not s:
        fail = _auto_failed.get(actor_id)
        return {"connected": False, "auto_available": len(_exchange_secret()) >= 32,
                "auto_error": fail[1] if fail else ""}
    u = s["user"]
    return {"connected": True, "automatic": bool(s.get("auto")), "email": u.get("email", ""),
            "name": u.get("full_name", ""), "role": u.get("role", "")}


def connected(actor_id: str) -> bool:
    return actor_id in _SESSIONS or auto_connect(actor_id)


def _refresh(actor_id: str, s: dict[str, Any]) -> bool:
    if not s.get("refresh"):
        return False
    status, res, new_refresh = _call("POST", "/auth/refresh", cookie=s["refresh"])
    if status != 200 or not isinstance(res, dict) or not res.get("access_token"):
        return False
    with _LOCK:
        s.update(token=res["access_token"], expires=time.time() + _ACCESS_TTL, refresh=new_refresh or s["refresh"])
    return True


def api(actor_id: str, method: str, path: str, body: Any = None, extra: dict[str, str] | None = None,
        raw_body: bytes | None = None, content_type: str = "", timeout: float = 15.0) -> tuple[int, Any]:
    """Call WayPoint as the signed-in user. Raises NotSignedIn when there is no (longer a) session."""
    s = _SESSIONS.get(actor_id)
    if not s and auto_connect(actor_id):
        s = _SESSIONS.get(actor_id)
    if not s:
        raise NotSignedIn("Sign in to WayPoint under Connect tools to use your WayPoint data.")
    if time.time() >= s["expires"]:
        _refresh(actor_id, s)
    kw = {"body": body, "extra": extra, "raw_body": raw_body, "content_type": content_type, "timeout": timeout}
    status, res, _ = _call(method, path, token=s["token"], **kw)
    if status == 401:
        if not _refresh(actor_id, s):
            with _LOCK:
                _SESSIONS.pop(actor_id, None)
            if not (s.get("auto") and auto_connect(actor_id)):
                raise NotSignedIn("Your WayPoint sign-in has expired. Sign in to WayPoint again under Connect tools.")
            s = _SESSIONS[actor_id]
        status, res, _ = _call(method, path, token=s["token"], **kw)
    return status, res
