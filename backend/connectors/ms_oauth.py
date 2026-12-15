"""Microsoft Entra ID sign-in (OAuth 2.0 auth code + PKCE) and delegated Microsoft Graph access.

Flow:
  1. Browser -> GET /api/auth/microsoft/login        -> 302 to login.microsoftonline.com
  2. Microsoft -> GET /api/auth/callback?code&state   -> tokens exchanged server-side
  3. Backend  -> 302 to the UI with a one-time `ms_code` (never the token itself)
  4. UI       -> POST /api/auth/microsoft/exchange    -> Cosmo session token + user

The Microsoft access/refresh tokens stay on the backend (memory + gitignored state/),
keyed by the Cosmo user_id, and are used for live SharePoint / OneDrive / Teams reads.
"""
import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.parse
from typing import Any

from backend.connectors.common import http_json
from backend.core.config import get_config
from backend.core.store import append_audit, emit, get_db, load, save

GRAPH = "https://graph.microsoft.com/v1.0"

# Delegated scopes that a normal (non-admin) user can consent to.
# Override with MICROSOFT_LOGIN_SCOPES in .env (space separated).
DEFAULT_LOGIN_SCOPES = (
    "openid profile email offline_access User.Read "
    "Files.Read.All Sites.Read.All Team.ReadBasic.All Channel.ReadBasic.All Calendars.Read"
)

_LOCK = threading.Lock()
_PENDING: dict[str, dict[str, Any]] = {}   # state -> {verifier, created}
_ONE_TIME: dict[str, dict[str, Any]] = {}  # ms_code -> {session, created}
_SESSIONS: dict[str, dict[str, Any]] = {}  # cosmo user_id -> ms token bundle
_STORE_KEY = "ms_sessions"


def _ui_base() -> str:
    explicit = os.environ.get("FRONTEND_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    parsed = urllib.parse.urlparse(get_config().microsoft_redirect_uri)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else "http://localhost:3000"


def login_scopes() -> str:
    return os.environ.get("MICROSOFT_LOGIN_SCOPES", "").strip() or DEFAULT_LOGIN_SCOPES


def _authority() -> str:
    cfg = get_config()
    return f"https://login.microsoftonline.com/{cfg.microsoft_tenant_id or 'common'}/oauth2/v2.0"


def status() -> dict[str, Any]:
    cfg = get_config()
    return {
        "configured": cfg.microsoft_account_configured,
        "tenant_set": bool(cfg.microsoft_tenant_id),
        "client_id_set": bool(cfg.microsoft_client_id),
        "client_secret_set": bool(cfg.microsoft_client_secret),
        "redirect_uri": cfg.microsoft_redirect_uri,
        "scopes": login_scopes().split(),
        "login_url": "/api/auth/microsoft/login",
    }


def _load_sessions() -> None:
    if _SESSIONS:
        return
    stored = load(_STORE_KEY, {})
    if isinstance(stored, dict):
        _SESSIONS.update(stored)


def _persist() -> None:
    save(_STORE_KEY, _SESSIONS)


def _purge_expired() -> None:
    cutoff = time.time() - 600
    for bucket in (_PENDING, _ONE_TIME):
        for k in [k for k, v in bucket.items() if v["created"] < cutoff]:
            bucket.pop(k, None)


def build_login_redirect() -> str:
    cfg = get_config()
    if not cfg.microsoft_account_configured:
        raise PermissionError(
            "Microsoft sign-in is not configured. Set MICROSOFT_TENANT_ID, MICROSOFT_CLIENT_ID and "
            "MICROSOFT_CLIENT_SECRET in .env, then restart the backend."
        )
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(24)
    with _LOCK:
        _purge_expired()
        _PENDING[state] = {"verifier": verifier, "created": time.time()}
    params = {
        "client_id": cfg.microsoft_client_id,
        "response_type": "code",
        "redirect_uri": cfg.microsoft_redirect_uri,
        "response_mode": "query",
        "scope": login_scopes(),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{_authority()}/authorize?{urllib.parse.urlencode(params)}"


def error_redirect(message: str) -> str:
    return f"{_ui_base()}/?ms_error={urllib.parse.quote(message[:300])}"


def _token_request(form: dict[str, str]) -> dict[str, Any]:
    cfg = get_config()
    body = urllib.parse.urlencode({
        "client_id": cfg.microsoft_client_id,
        "client_secret": cfg.microsoft_client_secret,
        **form,
    }).encode("utf-8")
    try:
        _, res = http_json(
            "POST",
            f"{_authority()}/token",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=body,
            retries=0,
        )
    except Exception as exc:  # http_json raises RuntimeError("HTTP 400 from ...: {aad error json}")
        msg = str(exc)
        brace = msg.find("{")
        if brace >= 0:
            try:
                err = json.loads(msg[brace:])
                msg = err.get("error_description") or err.get("error") or msg
            except Exception:
                pass
        raise PermissionError(f"Microsoft token request failed: {msg}") from exc
    if not isinstance(res, dict) or not res.get("access_token"):
        raise PermissionError(f"Microsoft token request failed: {res}")
    return res


def _decode_jwt_claims(jwt: str) -> dict[str, Any]:
    try:
        seg = jwt.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)).decode("utf-8"))
    except Exception:
        return {}


def _map_to_role(email: str, claims: dict[str, Any]) -> str:
    """Map a Microsoft account to a Cosmo role user_id: email match -> explicit map -> app role -> default."""
    from backend.core.store import users

    email_l = (email or "").lower()
    with get_db() as conn:
        row = conn.execute("select user_id from auth_users where is_active = 1 and lower(email) = ?", (email_l,)).fetchone()
    if row:
        return row["user_id"]

    for pair in os.environ.get("MICROSOFT_ROLE_MAP", "").split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip().lower() == email_l and v.strip():
                return v.strip()

    roles = {str(r) for r in (claims.get("roles") or [])}
    for u in users():
        if u.get("entra_role") in roles:
            return u["user_id"]

    default_role = os.environ.get("MICROSOFT_DEFAULT_ROLE", "").strip()
    if default_role:
        return default_role
    raise PermissionError(
        f"Microsoft account '{email or 'unknown'}' signed in, but is not mapped to a Cosmo role. "
        "Add it to MICROSOFT_ROLE_MAP or set MICROSOFT_DEFAULT_ROLE in .env."
    )


def handle_callback(query: dict[str, str]) -> str:
    """Exchange the auth code and return the UI URL to redirect the browser to."""
    if query.get("error"):
        return error_redirect(query.get("error_description") or query["error"])
    state = query.get("state", "")
    code = query.get("code", "")
    with _LOCK:
        pending = _PENDING.pop(state, None)
    if not pending or not code:
        return error_redirect("Microsoft sign-in expired or was started in another window. Please try again.")

    cfg = get_config()
    tok = _token_request({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": cfg.microsoft_redirect_uri,
        "code_verifier": pending["verifier"],
        "scope": login_scopes(),
    })
    claims = _decode_jwt_claims(tok.get("id_token", ""))
    _, me = http_json("GET", f"{GRAPH}/me", headers={"Authorization": f"Bearer {tok['access_token']}"})
    me = me if isinstance(me, dict) else {}
    email = (me.get("mail") or me.get("userPrincipalName") or claims.get("preferred_username") or "").lower()
    display = me.get("displayName") or claims.get("name") or email

    try:
        role_id = _map_to_role(email, claims)
    except PermissionError as exc:
        append_audit(email or "anonymous", "auth", "microsoft_login", "entra_id", "DENY", str(exc))
        return error_redirect(str(exc))

    bundle = {
        "user_id": role_id,
        "ms_email": email,
        "ms_name": display,
        "ms_oid": claims.get("oid", me.get("id", "")),
        "tenant_id": claims.get("tid", cfg.microsoft_tenant_id),
        "access_token": tok["access_token"],
        "refresh_token": tok.get("refresh_token", ""),
        "expires_at": time.time() + int(tok.get("expires_in", 3600)),
        "scopes": tok.get("scope", ""),
        "signed_in_at": time.time(),
    }
    with _LOCK:
        _load_sessions()
        _SESSIONS[role_id] = bundle
        _persist()
        one_time = secrets.token_urlsafe(24)
        _ONE_TIME[one_time] = {"user_id": role_id, "created": time.time()}
    append_audit(role_id, "auth", "microsoft_login", "entra_id", "ALLOW", f"Microsoft sign-in as {email}")
    emit("audit", f"Microsoft Entra ID sign-in: {display} ({email}) -> {role_id}")
    return f"{_ui_base()}/?ms_code={urllib.parse.quote(one_time)}"


def exchange_one_time_code(ms_code: str) -> dict[str, Any]:
    from backend.core import auth, tools
    from backend.core.store import user as get_user

    with _LOCK:
        entry = _ONE_TIME.pop(ms_code or "", None)
        _load_sessions()
        bundle = _SESSIONS.get(entry["user_id"]) if entry else None
    if not entry or not bundle or entry["created"] < time.time() - 300:
        raise PermissionError("Microsoft sign-in code is invalid or expired. Please sign in again.")

    base = get_user(entry["user_id"])
    seeded = {r["user_id"]: r for r in auth.public_role_directory()}.get(entry["user_id"], {})
    user_obj = {
        "user_id": base["user_id"],
        "handle": auth.handle_for(bundle["ms_email"], base["user_id"]),
        "email": bundle["ms_email"],
        "name": bundle["ms_name"],
        "role": base["role"],
        "team_space": base["team_space"],
        "team_space_label": base["team_space_label"],
        "primary_interface": base["primary_interface"],
        "entra_role": base["entra_role"],
        "waypoint_role": base["waypoint_role"],
        "groups": base["groups"],
        "can_approve_stages": base.get("can_approve_stages", seeded.get("can_approve_stages", [])),
        "is_primary_role": True,
        "auth_provider": "microsoft",
    }
    tools.ensure_default_connections(user_obj["user_id"])
    return {"ok": True, "token": auth.issue_token(user_obj), "user": user_obj}


def has_session(user_id: str) -> bool:
    with _LOCK:
        _load_sessions()
        return user_id in _SESSIONS


def sign_out(user_id: str) -> dict[str, Any]:
    with _LOCK:
        _load_sessions()
        _SESSIONS.pop(user_id, None)
        _persist()
    return {"ok": True}


def get_user_token(user_id: str) -> str:
    with _LOCK:
        _load_sessions()
        bundle = _SESSIONS.get(user_id)
    if not bundle:
        raise PermissionError("No Microsoft account connected. Use 'Continue with Microsoft' to sign in.")
    if bundle["expires_at"] > time.time() + 120:
        return bundle["access_token"]
    if not bundle.get("refresh_token"):
        raise PermissionError("Microsoft session expired. Please sign in with Microsoft again.")
    tok = _token_request({
        "grant_type": "refresh_token",
        "refresh_token": bundle["refresh_token"],
        "scope": login_scopes(),
    })
    with _LOCK:
        bundle.update({
            "access_token": tok["access_token"],
            "refresh_token": tok.get("refresh_token", bundle["refresh_token"]),
            "expires_at": time.time() + int(tok.get("expires_in", 3600)),
        })
        _SESSIONS[user_id] = bundle
        _persist()
    return bundle["access_token"]


def graph_get(user_id: str, path: str, extra_headers: dict[str, str] | None = None) -> Any:
    token = get_user_token(user_id)
    url = path if path.startswith("http") else f"{GRAPH}{path}"
    try:
        _, res = http_json("GET", url, headers={"Authorization": f"Bearer {token}", **(extra_headers or {})}, retries=1)
    except Exception as exc:
        raise PermissionError(f"Microsoft Graph call failed ({path}): {exc}") from exc
    return res


def graph_post(user_id: str, path: str, body: dict[str, Any]) -> Any:
    token = get_user_token(user_id)
    try:
        _, res = http_json("POST", f"{GRAPH}{path}", headers={"Authorization": f"Bearer {token}"}, body=body, retries=1)
    except Exception as exc:
        raise PermissionError(f"Microsoft Graph call failed ({path}): {exc}") from exc
    return res


def _safe(fn, default):
    try:
        return fn()
    except Exception as exc:
        return {"error": str(exc)} if default is None else default


def me(user_id: str) -> dict[str, Any]:
    with _LOCK:
        _load_sessions()
        bundle = dict(_SESSIONS.get(user_id) or {})
    if not bundle:
        return {"connected": False, **status()}
    profile = _safe(lambda: graph_get(user_id, "/me?$select=displayName,mail,userPrincipalName,jobTitle,officeLocation"), None)
    return {
        "connected": True,
        "email": bundle.get("ms_email"),
        "name": bundle.get("ms_name"),
        "tenant_id": bundle.get("tenant_id"),
        "scopes": (bundle.get("scopes") or "").split(),
        "profile": profile,
    }


def list_sharepoint_sites(user_id: str, search: str = "*") -> list[dict[str, Any]]:
    res = graph_get(user_id, f"/sites?search={urllib.parse.quote(search or '*')}&$top=25")
    return [
        {"id": s.get("id"), "name": s.get("displayName") or s.get("name"), "web_url": s.get("webUrl"), "description": s.get("description", "")}
        for s in (res.get("value", []) if isinstance(res, dict) else [])
    ]


def list_site_files(user_id: str, site_id: str = "", drive_id: str = "") -> list[dict[str, Any]]:
    cfg = get_config()
    d_id = drive_id or cfg.sharepoint_drive_id
    s_id = site_id or cfg.sharepoint_site_id
    if d_id:
        path = f"/drives/{d_id}/root/children?$top=50"
    elif s_id:
        path = f"/sites/{s_id}/drive/root/children?$top=50"
    else:
        path = "/me/drive/recent?$top=25"
    res = graph_get(user_id, path)
    return [_file_row(i) for i in (res.get("value", []) if isinstance(res, dict) else [])]


def _file_row(i: dict[str, Any]) -> dict[str, Any]:
    remote = i.get("remoteItem") or {}
    return {
        "id": i.get("id"),
        "name": i.get("name") or remote.get("name"),
        "web_url": i.get("webUrl") or remote.get("webUrl"),
        "size": i.get("size") or remote.get("size"),
        "modified": i.get("lastModifiedDateTime") or remote.get("lastModifiedDateTime"),
        "modified_by": ((i.get("lastModifiedBy") or remote.get("lastModifiedBy") or {}).get("user") or {}).get("displayName", ""),
        "is_folder": "folder" in i or "folder" in remote,
        "drive_id": (i.get("parentReference") or remote.get("parentReference") or {}).get("driveId"),
    }


def search_files(user_id: str, query: str, size: int = 10) -> list[dict[str, Any]]:
    """Microsoft Search across SharePoint + OneDrive files the signed-in user can open."""
    body = {"requests": [{"entityTypes": ["driveItem"], "query": {"queryString": query}, "from": 0, "size": size}]}
    res = graph_post(user_id, "/search/query", body)
    hits: list[dict[str, Any]] = []
    for container in (res.get("value", []) if isinstance(res, dict) else []):
        for hc in container.get("hitsContainers", []):
            for h in hc.get("hits", []):
                r = h.get("resource", {})
                row = _file_row(r)
                row["summary"] = h.get("summary", "")
                hits.append(row)
    return hits


def list_joined_teams(user_id: str) -> list[dict[str, Any]]:
    res = graph_get(user_id, "/me/joinedTeams?$select=id,displayName,description")
    return [
        {"id": t.get("id"), "name": t.get("displayName"), "description": t.get("description", "")}
        for t in (res.get("value", []) if isinstance(res, dict) else [])
    ]


def list_team_channels(user_id: str, team_id: str) -> list[dict[str, Any]]:
    res = graph_get(user_id, f"/teams/{team_id}/channels?$select=id,displayName,description,webUrl")
    return [
        {"id": c.get("id"), "name": c.get("displayName"), "description": c.get("description", ""), "web_url": c.get("webUrl")}
        for c in (res.get("value", []) if isinstance(res, dict) else [])
    ]


def list_channel_messages(user_id: str, team_id: str, channel_id: str, top: int = 20) -> list[dict[str, Any]]:
    """Needs ChannelMessage.Read.All (admin consent). Add it to MICROSOFT_LOGIN_SCOPES once approved."""
    res = graph_get(user_id, f"/teams/{team_id}/channels/{channel_id}/messages?$top={top}")
    out = []
    for m in (res.get("value", []) if isinstance(res, dict) else []):
        sender = ((m.get("from") or {}).get("user") or {}).get("displayName", "")
        out.append({
            "id": m.get("id"),
            "from": sender,
            "created": m.get("createdDateTime"),
            "text": (m.get("body") or {}).get("content", ""),
            "web_url": m.get("webUrl"),
        })
    return out


def upcoming_events(user_id: str, top: int = 10) -> list[dict[str, Any]]:
    res = graph_get(
        user_id,
        f"/me/events?$top={top}&$orderby=start/dateTime&$select=subject,start,end,organizer,onlineMeeting,webLink",
    )
    return [
        {
            "subject": e.get("subject"),
            "start": (e.get("start") or {}).get("dateTime"),
            "end": (e.get("end") or {}).get("dateTime"),
            "organizer": ((e.get("organizer") or {}).get("emailAddress") or {}).get("name", ""),
            "join_url": (e.get("onlineMeeting") or {}).get("joinUrl"),
            "web_url": e.get("webLink"),
        }
        for e in (res.get("value", []) if isinstance(res, dict) else [])
    ]


def workspace_overview(user_id: str) -> dict[str, Any]:
    """One call for the UI: profile + recent files + SharePoint sites + Teams + calendar."""
    if not has_session(user_id):
        return {"connected": False, **status()}
    return {
        "connected": True,
        "me": me(user_id),
        "recent_files": _safe(lambda: list_site_files(user_id), []),
        "sites": _safe(lambda: list_sharepoint_sites(user_id), []),
        "teams": _safe(lambda: list_joined_teams(user_id), []),
        "events": _safe(lambda: upcoming_events(user_id, 5), []),
    }


def live_answer(user_id: str, question: str, scope: str) -> dict[str, Any] | None:
    """Answer an @m365 / @teams question from the user's live Microsoft 365 tenant, if connected."""
    if not has_session(user_id):
        return None
    lines: list[str] = []
    sources: list[str] = []
    if scope == "m365":
        query = question.strip() or "*"
        hits = _safe(lambda: search_files(user_id, query, 8), [])
        if not hits:
            hits = _safe(lambda: list_site_files(user_id), [])[:8]
            lines.append("No SharePoint/OneDrive files matched that search. Your most recent files:")
        else:
            lines.append(f"Live Microsoft 365 results for '{query}':")
        for h in hits:
            who = f" · edited by {h['modified_by']}" if h.get("modified_by") else ""
            lines.append(f"- {h['name']} ({(h.get('modified') or '')[:10]}{who}) — {h.get('web_url') or ''}")
            if h.get("web_url"):
                sources.append(h["web_url"])
    elif scope == "teams":
        teams = _safe(lambda: list_joined_teams(user_id), [])
        events = _safe(lambda: upcoming_events(user_id, 5), [])
        lines.append(f"Live Microsoft Teams — you are a member of {len(teams)} team(s):")
        for t in teams[:8]:
            chans = _safe(lambda tid=t["id"]: list_team_channels(user_id, tid), [])
            names = ", ".join(c["name"] for c in chans[:6]) or "no channels visible"
            lines.append(f"- {t['name']}: {names}")
        if events:
            lines.append("Upcoming meetings:")
            for e in events:
                lines.append(f"- {(e.get('start') or '')[:16].replace('T', ' ')} {e['subject']} (organizer: {e['organizer']})")
    else:
        return None
    if len(lines) <= 1:
        return None
    return {"answer": "\n".join(lines), "sources": sources[:8]}
