"""Microsoft Entra ID sign-in: delegated OAuth 2.0 authorization-code flow with PKCE.

Rules this module enforces:
- Delegated only. Every Graph call uses the signed-in user's own token; there is no app-only
  (client-credentials grant) token anywhere in the codebase.
- Single tenant. The id_token's tenant must equal MICROSOFT_TENANT_ID.
- Allow-list. Only accounts listed in MICROSOFT_ALLOWED_ACCOUNTS (UPN/email or Entra object id)
  may sign in. An empty list denies everyone (fail-closed).
- Session binding. A Graph session is bound to one Cosmo session token (claim `msid`), never to a
  role id, so another sign-in to the same role cannot reach this account's Microsoft data.
- Tokens never leave the backend: not in API responses, not in logs, not in the audit ledger.
  At rest they are sealed with AES-GCM; without the `cryptography` package they stay in memory only.
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.connectors.common import _StripAuthRedirectHandler
from backend.core.config import get_config
from backend.core.store import append_audit, emit, load, save

GRAPH = "https://graph.microsoft.com/v1.0"
GRAPH_DEFAULT = "https://graph.microsoft.com/.default"
# `.default` asks Entra for exactly the delegated permissions the admin consented to on the app
# registration, so sign-in never fails on an unconsented scope and the token lists what was granted.
DEFAULT_LOGIN_SCOPES = f"openid profile email offline_access {GRAPH_DEFAULT}"
SESSION_TTL = 8 * 3600
_STORE_KEY = "ms_sessions_v2"
_LEGACY_KEY = "ms_sessions"  # plaintext tokens from the old module; wiped on load

_LOCK = threading.RLock()
_PENDING: dict[str, dict[str, Any]] = {}    # state -> {verifier, nonce, created}
_ONE_TIME: dict[str, dict[str, Any]] = {}   # ms_code -> {msid, created}
_SESSIONS: dict[str, dict[str, Any]] = {}   # msid -> session bundle
_LOADED = False
_CURRENT: contextvars.ContextVar[str] = contextvars.ContextVar("cosmo_ms_session", default="")


class MicrosoftNotConnected(PermissionError):
    """No Microsoft session is bound to this request."""


class GraphError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"Microsoft Graph {status} {code}: {message}")
        self.status = status
        self.code = code


# ---------------------------------------------------------------- configuration

def login_scopes() -> str:
    return os.environ.get("MICROSOFT_LOGIN_SCOPES", "").strip() or DEFAULT_LOGIN_SCOPES


def allowed_accounts() -> set[str]:
    return {a.strip().lower() for a in os.environ.get("MICROSOFT_ALLOWED_ACCOUNTS", "").split(",") if a.strip()}


_GUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


def _tenant() -> str:
    tid = get_config().microsoft_tenant_id.strip()
    if not _GUID_RE.match(tid):
        raise PermissionError("MICROSOFT_TENANT_ID must be your tenant's GUID (single-tenant app).")
    return tid


def _authority() -> str:
    return f"https://login.microsoftonline.com/{_tenant()}/oauth2/v2.0"


def _ui_base() -> str:
    explicit = os.environ.get("FRONTEND_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    parsed = urllib.parse.urlparse(get_config().microsoft_redirect_uri)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else "http://localhost:3000"


def app_origins() -> set[str]:
    """Origins a sign-in may return to: the main UI plus COSMO_APP_ORIGINS (comma-separated, exact scheme://host:port)."""
    extra = {o.strip().rstrip("/") for o in os.environ.get("COSMO_APP_ORIGINS", "").split(",") if o.strip()}
    return {_ui_base()} | extra


def return_base(return_to: str | None) -> str:
    """The allowlisted origin of `return_to`, else the main UI (never an open redirect)."""
    if return_to:
        u = urllib.parse.urlparse(return_to)
        origin = f"{u.scheme}://{u.netloc}".rstrip("/") if u.scheme in ("http", "https") and u.netloc else ""
        if origin and origin in app_origins():
            return origin
    return _ui_base()


def status() -> dict[str, Any]:
    """Public: what the sign-in page needs. No tenant ids, client ids, accounts or tokens."""
    cfg = get_config()
    return {
        "configured": cfg.microsoft_account_configured,
        "allowed_accounts_configured": bool(allowed_accounts()),
        "login_url": "/api/auth/microsoft/login",
        "delegated_only": True,
    }


def fingerprint(value: str) -> str:
    """Stable, non-reversible account reference for audit entries (no names or emails in the ledger)."""
    return "acct-" + hashlib.sha256((value or "").lower().encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------- token sealing at rest

def _aead():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        return None
    from backend.core.config import load_env

    load_env()
    secret = os.environ.get("TOKEN_ENCRYPTION_KEY", "") or os.environ.get("SESSION_SECRET", "")
    if not secret:
        return None
    return AESGCM(hashlib.sha256(b"cosmo-ms-token-seal|" + secret.encode("utf-8")).digest())


def _seal(data: dict[str, Any]) -> str | None:
    aead = _aead()
    if not aead:
        return None
    nonce = secrets.token_bytes(12)
    return base64.b64encode(nonce + aead.encrypt(nonce, json.dumps(data).encode("utf-8"), b"ms")).decode("ascii")


def _unseal(blob: str) -> dict[str, Any] | None:
    aead = _aead()
    if not aead or not blob:
        return None
    try:
        raw = base64.b64decode(blob)
        return json.loads(aead.decrypt(raw[:12], raw[12:], b"ms").decode("utf-8"))
    except Exception:
        return None


_SECRET_FIELDS = ("access_token", "refresh_token", "ms_email", "ms_name", "oid", "entra_groups")


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    if load(_LEGACY_KEY, {}):
        save(_LEGACY_KEY, {})  # drop plaintext tokens written by the previous version
    stored = load(_STORE_KEY, {})
    now_ts = time.time()
    for msid, rec in (stored.items() if isinstance(stored, dict) else []):
        if rec.get("session_expires", 0) < now_ts:
            continue
        secrets_part = _unseal(rec.get("sealed", ""))
        if not secrets_part:
            continue
        _SESSIONS[msid] = {**{k: v for k, v in rec.items() if k != "sealed"}, **secrets_part}


def _persist() -> None:
    out: dict[str, Any] = {}
    for msid, b in _SESSIONS.items():
        sealed = _seal({k: b.get(k, "") for k in _SECRET_FIELDS})
        if not sealed:
            continue  # no cipher available: keep this session in memory only
        out[msid] = {**{k: v for k, v in b.items() if k not in _SECRET_FIELDS}, "sealed": sealed}
    save(_STORE_KEY, out)


def _purge() -> None:
    cutoff = time.time() - 600
    for bucket in (_PENDING, _ONE_TIME):
        for k in [k for k, v in bucket.items() if v["created"] < cutoff]:
            bucket.pop(k, None)
    now_ts = time.time()
    for k in [k for k, v in _SESSIONS.items() if v.get("session_expires", 0) < now_ts]:
        _SESSIONS.pop(k, None)


# ---------------------------------------------------------------- sign-in flow

def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_login_redirect(return_to: str | None = None) -> str:
    cfg = get_config()
    if not cfg.microsoft_account_configured:
        raise PermissionError("Microsoft sign-in is not configured (MICROSOFT_TENANT_ID, MICROSOFT_CLIENT_ID, MICROSOFT_CLIENT_SECRET).")
    if not allowed_accounts():
        raise PermissionError("Microsoft sign-in is locked: MICROSOFT_ALLOWED_ACCOUNTS is empty.")
    verifier, challenge = _pkce_pair()
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    with _LOCK:
        _purge()
        _PENDING[state] = {"verifier": verifier, "nonce": nonce, "created": time.time(), "ui": return_base(return_to)}
    params = {
        "client_id": cfg.microsoft_client_id,
        "response_type": "code",
        "redirect_uri": cfg.microsoft_redirect_uri,
        "response_mode": "query",
        "scope": login_scopes(),
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{_authority()}/authorize?{urllib.parse.urlencode(params)}"


def error_redirect(message: str, ui: str | None = None) -> str:
    return f"{ui or _ui_base()}/?ms_error={urllib.parse.quote(message[:300])}"


def _token_request(form: dict[str, str]) -> dict[str, Any]:
    cfg = get_config()
    body = urllib.parse.urlencode({"client_id": cfg.microsoft_client_id, "client_secret": cfg.microsoft_client_secret, **form}).encode("utf-8")
    req = urllib.request.Request(f"{_authority()}/token", data=body, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            res = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err = json.loads(exc.read().decode("utf-8"))
            msg = str(err.get("error_description") or err.get("error") or exc.code).split("\r\n")[0]
        except Exception:
            msg = f"HTTP {exc.code}"
        raise PermissionError(f"Microsoft token request failed: {msg}") from None
    except urllib.error.URLError as exc:
        raise PermissionError(f"Microsoft token endpoint unreachable: {exc.reason}") from None
    if not isinstance(res, dict) or not res.get("access_token"):
        raise PermissionError("Microsoft token request returned no access token.")
    return res


def _jwt_claims(jwt: str) -> dict[str, Any]:
    try:
        seg = jwt.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)).decode("utf-8"))
    except Exception:
        return {}


def _validate_id_token(claims: dict[str, Any], nonce: str) -> None:
    """The id_token came straight from the token endpoint over TLS (OIDC §3.1.3.7), so check its claims."""
    cfg = get_config()
    tid = _tenant()
    if claims.get("aud") != cfg.microsoft_client_id:
        raise PermissionError("Microsoft id_token audience does not match this app.")
    if str(claims.get("tid", "")).lower() != tid.lower():
        raise PermissionError("Microsoft account belongs to a different tenant.")
    if claims.get("iss") != f"https://login.microsoftonline.com/{tid}/v2.0":
        raise PermissionError("Microsoft id_token issuer is not this tenant.")
    if claims.get("nonce") != nonce:
        raise PermissionError("Microsoft sign-in nonce mismatch.")
    if float(claims.get("exp", 0)) < time.time() - 60:
        raise PermissionError("Microsoft id_token has expired.")


def _account_allowed(claims: dict[str, Any]) -> bool:
    allow = allowed_accounts()
    ids = {str(claims.get(k, "")).strip().lower() for k in ("preferred_username", "email", "upn", "oid")}
    return bool(allow & {i for i in ids if i})


def _map_to_role(claims: dict[str, Any]) -> tuple[str, str]:
    """An allowed account signs in as itself. Cosmo has no roles of its own: permissions come from
    the connected tools (Graph delegated permissions, GitHub repository permission, WayPoint)."""
    from backend.core.store import primary_role_id

    return primary_role_id(), "signed_in_account"


def handle_callback(query: dict[str, str]) -> str:
    """Exchange the auth code (PKCE) and return the UI URL to send the browser to."""
    with _LOCK:
        pending = _PENDING.pop(query.get("state", ""), None)
    ui = (pending or {}).get("ui") or _ui_base()
    if query.get("error"):
        return error_redirect(query.get("error_description") or query["error"], ui)
    if not pending or not query.get("code"):
        return error_redirect("Microsoft sign-in expired or was started in another window. Please try again.", ui)
    cfg = get_config()
    tok = _token_request({
        "grant_type": "authorization_code",
        "code": query["code"],
        "redirect_uri": cfg.microsoft_redirect_uri,
        "code_verifier": pending["verifier"],
        "scope": login_scopes(),
    })
    claims = _jwt_claims(tok.get("id_token", ""))
    fp = fingerprint(str(claims.get("oid", "")))
    try:
        _validate_id_token(claims, pending["nonce"])
        if not _account_allowed(claims):
            raise PermissionError("This Microsoft account is not allowed to sign in during this phase.")
        role_id, role_source = _map_to_role(claims)
    except PermissionError as exc:
        append_audit(fp, "auth", "microsoft_login", "entra_id", "DENY", str(exc))
        emit("audit", f"Microsoft sign-in denied ({fp}): {exc}")
        return error_redirect(str(exc))

    msid = secrets.token_urlsafe(24)
    bundle = {
        "msid": msid,
        "role_id": role_id,
        "account_fp": fp,
        "role_source": role_source,
        "app_roles": [str(r) for r in (claims.get("roles") or [])],
        # Entra claims used as-is for authorization context (sealed at rest with the tokens).
        "oid": str(claims.get("oid") or ""),
        "entra_groups": [str(g) for g in (claims.get("groups") or [])],
        "groups_overage": "groups" in (claims.get("_claim_names") or {}),
        # The signed-in person's own identity, shown only in their own session. Sealed at rest with
        # the tokens; never written to the audit ledger, events or data files.
        "ms_email": str(claims.get("preferred_username") or claims.get("email") or "").lower(),
        "ms_name": str(claims.get("name") or ""),
        "tenant_id": claims.get("tid"),
        "access_token": tok["access_token"],
        "refresh_token": tok.get("refresh_token", ""),
        "expires_at": time.time() + int(tok.get("expires_in", 3600)),
        "scopes": normalize_scopes(tok.get("scope", "")),
        "signed_in_at": time.time(),
        "session_expires": time.time() + SESSION_TTL,
    }
    with _LOCK:
        _load()
        _purge()
        _SESSIONS[msid] = bundle
        _persist()
        one_time = secrets.token_urlsafe(24)
        _ONE_TIME[one_time] = {"msid": msid, "created": time.time()}
    append_audit(role_id, "auth", "microsoft_login", "entra_id", "ALLOW",
                 f"Delegated Microsoft sign-in ({fp}) as {role_id} via {role_source}; granted scopes: {' '.join(bundle['scopes'])}")
    emit("audit", f"Microsoft Entra ID sign-in ({fp}) -> {role_id}")
    return f"{ui}/?ms_code={urllib.parse.quote(one_time)}"


def exchange_one_time_code(ms_code: str) -> dict[str, Any]:
    """Swap the one-time code for a Cosmo session token carrying the `msid` claim. No Graph token is returned."""
    from backend.core import auth, tools
    from backend.core.store import user as get_user

    with _LOCK:
        _load()
        entry = _ONE_TIME.pop(ms_code or "", None)
        bundle = _SESSIONS.get(entry["msid"]) if entry else None
    if not entry or not bundle or entry["created"] < time.time() - 300:
        raise PermissionError("Microsoft sign-in code is invalid or expired. Please sign in again.")
    base = get_user(bundle["role_id"])
    user_obj = {
        "user_id": base["user_id"],
        "handle": auth.handle_for("", base["user_id"]),
        "email": bundle.get("ms_email", ""),
        "name": bundle.get("ms_name") or base["role"],
        "role": base["role"],
        "team_space": base["team_space"],
        "team_space_label": base["team_space_label"],
        "primary_interface": base["primary_interface"],
        "entra_role": base["entra_role"],
        "waypoint_role": base["waypoint_role"],
        "groups": base["groups"],
        "can_approve_stages": base.get("can_approve_stages", []),
        "is_primary_role": True,
        "auth_provider": "microsoft",
    }
    tools.ensure_default_connections(user_obj["user_id"])
    ttl = max(60, int(bundle["session_expires"] - time.time()))
    token = auth.issue_token(user_obj, ttl_seconds=ttl, extra_claims={"msid": bundle["msid"], "auth_provider": "microsoft"})
    return {"ok": True, "token": token, "user": user_obj}


# ---------------------------------------------------------------- request binding

def bind_request(headers: Any) -> contextvars.Token:
    """Bind the Microsoft session named in the caller's verified Cosmo token to this request (if any)."""
    from backend.core import auth

    msid = ""
    auth_header = ""
    for k, v in (headers.items() if hasattr(headers, "items") else []):
        if str(k).lower() == "authorization":
            auth_header = str(v).strip()
            break
    if auth_header.lower().startswith("bearer "):
        claims = auth.verify_token(auth_header[7:].strip()) or {}
        msid = str(claims.get("msid") or "")
    return _CURRENT.set(msid)


def unbind(token: contextvars.Token) -> None:
    _CURRENT.reset(token)


def current_session(actor_id: str) -> dict[str, Any]:
    msid = _CURRENT.get()
    with _LOCK:
        _load()
        _purge()
        bundle = _SESSIONS.get(msid) if msid else None
    if not bundle:
        raise MicrosoftNotConnected("Sign in with Microsoft to load live Microsoft 365 data.")
    if bundle["role_id"] != actor_id:
        append_audit(actor_id, "auth", "ms_session_bind", "entra_id", "DENY", "Microsoft session belongs to a different role")
        raise PermissionError("This Microsoft session is not bound to the requesting role.")
    return bundle


def active_sessions() -> list[dict[str, str]]:
    """Live sessions for background work (the scheduled brief): session id and Cosmo role only, never tokens."""
    with _LOCK:
        _load()
        _purge()
        return [{"msid": k, "actor_id": str(v.get("role_id") or "")} for k, v in _SESSIONS.items() if v.get("role_id")]


def connected_actors() -> list[str]:
    return list(dict.fromkeys(s["actor_id"] for s in active_sessions()))


def bind_session(msid: str) -> contextvars.Token:
    """Act under one signed-in person's own delegated session for a background run (unbind() when done)."""
    return _CURRENT.set(str(msid or ""))


def session_alive(msid: str) -> bool:
    """True while the Microsoft session behind a Cosmo token still exists (not signed out, expired or dropped)."""
    if not msid:
        return False
    with _LOCK:
        _load()
        _purge()
        return msid in _SESSIONS


def is_connected(actor_id: str) -> bool:
    try:
        current_session(actor_id)
        return True
    except PermissionError:
        return False


def sign_out_current() -> dict[str, Any]:
    msid = _CURRENT.get()
    with _LOCK:
        _load()
        bundle = _SESSIONS.pop(msid, None) if msid else None
        _persist()
    if bundle:
        append_audit(bundle["role_id"], "auth", "microsoft_logout", "entra_id", "ALLOW", f"Signed out ({bundle['account_fp']})")
    return {"ok": True}


def _access_token(bundle: dict[str, Any]) -> str:
    if bundle["expires_at"] > time.time() + 120:
        return bundle["access_token"]
    if not bundle.get("refresh_token"):
        raise MicrosoftNotConnected("Microsoft session expired. Please sign in with Microsoft again.")
    try:
        tok = _token_request({"grant_type": "refresh_token", "refresh_token": bundle["refresh_token"], "scope": login_scopes()})
    except PermissionError:
        with _LOCK:
            _SESSIONS.pop(bundle["msid"], None)
            _persist()
        raise MicrosoftNotConnected("Microsoft session could not be refreshed. Please sign in with Microsoft again.") from None
    with _LOCK:
        bundle.update({
            "access_token": tok["access_token"],
            "refresh_token": tok.get("refresh_token", bundle["refresh_token"]),
            "expires_at": time.time() + int(tok.get("expires_in", 3600)),
            "scopes": normalize_scopes(tok.get("scope", "")) or bundle["scopes"],
        })
        _persist()
    return bundle["access_token"]


# ---------------------------------------------------------------- scopes

def normalize_scopes(scope: str) -> list[str]:
    out = []
    for s in (scope or "").split():
        s = s.rsplit("/", 1)[-1] if s.startswith("https://") else s
        if s and s not in out:
            out.append(s)
    return out


CAPABILITIES: dict[str, tuple[str, ...]] = {
    "files": ("Files.Read", "Files.Read.All", "Files.ReadWrite", "Files.ReadWrite.All", "Sites.Read.All", "Sites.ReadWrite.All"),
    "sites": ("Sites.Read.All", "Sites.ReadWrite.All", "Sites.Manage.All", "Sites.FullControl.All"),
    "teams": ("Team.ReadBasic.All", "TeamSettings.Read.All", "TeamSettings.ReadWrite.All", "Group.Read.All", "Group.ReadWrite.All"),
    "channels": ("Channel.ReadBasic.All", "ChannelSettings.Read.All", "ChannelSettings.ReadWrite.All", "Group.Read.All", "Group.ReadWrite.All"),
    "channel_files": ("Files.Read.All", "Files.ReadWrite.All", "Sites.Read.All", "Sites.ReadWrite.All", "Group.Read.All"),
    "channel_messages": ("ChannelMessage.Read.All", "Group.Read.All", "Group.ReadWrite.All"),
    "calendar": ("Calendars.Read", "Calendars.ReadBasic", "Calendars.ReadWrite"),
    # The signed-in person's own 1:1 / group chats (who messaged or @mentioned you). Read-only.
    "chats": ("Chat.ReadBasic", "Chat.Read", "Chat.ReadWrite"),
    "chat_messages": ("Chat.Read", "Chat.ReadWrite"),
    # Members of chats / teams / channels, the company directory, and free/busy.
    "chat_members": ("ChatMember.Read", "ChatMember.ReadWrite", "Chat.ReadBasic", "Chat.Read", "Chat.ReadWrite"),
    "team_members": ("TeamMember.Read.All", "TeamMember.ReadWrite.All", "Group.Read.All", "Group.ReadWrite.All"),
    "channel_members": ("ChannelMember.Read.All", "ChannelMember.ReadWrite.All"),
    "people_search": ("User.ReadBasic.All", "User.Read.All", "Directory.Read.All"),
    "free_busy": ("Calendars.ReadBasic", "Calendars.Read", "Calendars.ReadWrite"),
    # The person's own mailbox, read only when already granted (meeting context for an invite with no agenda).
    "mail": ("Mail.Read", "Mail.ReadBasic", "Mail.ReadWrite"),
    # Write capabilities: used only by confirmed, user-initiated actions (backend/core/actions.py).
    "book_meeting": ("Calendars.ReadWrite",),
    "post_channel_message": ("ChannelMessage.Send",),
    "write_files": ("Files.ReadWrite", "Files.ReadWrite.All", "Sites.ReadWrite.All"),
    "send_chat": ("ChatMessage.Send", "Chat.ReadWrite"),
    "create_chat": ("Chat.Create", "Chat.ReadWrite"),
    "share_files": ("Files.ReadWrite.All", "Sites.ReadWrite.All", "Files.ReadWrite"),
}


# The exact delegated permission to ask an admin for when a capability is missing (least privilege first).
CAPABILITY_ASK: dict[str, str] = {
    "files": "Files.Read.All", "sites": "Sites.Read.All", "teams": "Team.ReadBasic.All", "channels": "Channel.ReadBasic.All",
    "channel_files": "Files.Read.All", "channel_messages": "ChannelMessage.Read.All", "calendar": "Calendars.Read",
    "chats": "Chat.ReadBasic", "chat_messages": "Chat.Read", "post_channel_message": "ChannelMessage.Send",
    "write_files": "Files.ReadWrite.All", "chat_members": "ChatMember.Read", "team_members": "TeamMember.Read.All",
    "channel_members": "ChannelMember.Read.All", "people_search": "User.ReadBasic.All", "free_busy": "Calendars.ReadBasic",
    "book_meeting": "Calendars.ReadWrite", "send_chat": "ChatMessage.Send", "create_chat": "Chat.Create",
    "share_files": "Files.ReadWrite.All",
}


def _jwt_claims(token: str) -> dict[str, Any]:
    """Read the claims of the access token Microsoft issued (introspection only: Graph validates the signature)."""
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:
        return {}


def token_scopes(actor_id: str) -> dict[str, Any]:
    """Scopes actually granted on the live access token (its `scp` claim), refreshing it first if needed.
    Falls back to the scope list from the token response when the token is not a readable JWT."""
    bundle = current_session(actor_id)
    tok = _access_token(bundle)
    claims = _jwt_claims(tok)
    scp = str(claims.get("scp") or "").split()
    if scp:
        return {"scopes": sorted(scp), "source": "access token scp claim", "expires_at": claims.get("exp")}
    return {"scopes": sorted(x for x in bundle.get("scopes", []) if "." in x), "source": "token response scope"}


def capabilities(scopes: list[str]) -> dict[str, bool]:
    granted = {s.lower() for s in scopes}
    return {cap: any(s.lower() in granted for s in needed) for cap, needed in CAPABILITIES.items()}


def write_scopes(scopes: list[str]) -> list[str]:
    """Scopes on the token that allow writes. Used only by confirmed, user-initiated actions."""
    return [s for s in scopes if re.search(r"ReadWrite|\.Send|Manage|FullControl|\.Create", s)]


# ---------------------------------------------------------------- Graph transport (read-only allow-list)

_FORBIDDEN = re.compile(r"(^|/)(users|mailFolders|contacts|onlineMeetings|communications)(/|$)", re.I)
_DIRECTORY = re.compile(r"^/users$")           # directory search only (GET /users?$filter=...): never another user's data
_GET_PREFIXES = ("/me", "/sites", "/drives/", "/teams/", "/search/", "/shares/")
# The person's own chats: GET only, list + messages. Never other users' chats, never writes.
_CHAT_GET = (re.compile(r"^/me/chats$"), re.compile(r"^/chats/[^/]+/messages$"), re.compile(r"^/me/chats/[^/]+/messages$"),
             re.compile(r"^/chats/[^/]+/members$"))
_POST_ALLOWED = (re.compile(r"^/search/query$"), re.compile(r"^/drives/[^/]+/items/[^/]+/preview$"),
                 re.compile(r"^/me/calendar/getSchedule$"))     # free/busy: reads availability, changes nothing
# Writes the app can make, and only from a confirmed action (graph(..., write=True)).
# Microsoft 365 writes, each only from an action the user reviewed and approved (graph(..., write=True)):
# a calendar event; a 1:1 chat with one named person (Graph returns the existing one) and a message in it;
# read access to one file for the people it is sent to.
_WRITE_ALLOWED: tuple = (("POST", re.compile(r"^/me/events$")),
                         ("POST", re.compile(r"^/chats$")),
                         ("POST", re.compile(r"^/chats/[^/]+/messages$")),
                         ("POST", re.compile(r"^/drives/[^/]+/items/[^/]+/invite$")),
                         # a file the user attached in chat, into their own OneDrive "Cosmo uploads" folder
                         ("PUT", re.compile(r"^/me/drive/root:/Cosmo%20uploads/[^/:]+:/content$")),
                         ("POST", re.compile(r"^/me/drive/root:/Cosmo%20uploads/[^/:]+:/createUploadSession$")))
_ID_RE = re.compile(r"^[A-Za-z0-9!_.,:@=\-]{1,400}$")


def graph_id(value: str, what: str = "id") -> str:
    """Validate and URL-encode a Graph id taken from a request (blocks path traversal like '../users')."""
    value = str(value or "").strip()
    if not _ID_RE.match(value) or ".." in value:
        raise ValueError(f"Invalid {what}.")
    return urllib.parse.quote(value, safe="!,:@=")


def _check_path(method: str, path: str, write: bool = False) -> None:
    bare = path.split("?", 1)[0]
    if method == "GET" and not write and _DIRECTORY.match(bare):
        return
    if _FORBIDDEN.search(bare) or bare.lower().startswith("/me/messages"):
        # /chats (1:1 and group DMs), other users, mail and calls are never read.
        raise PermissionError(f"Blocked Graph path {bare}: outside the read-only allow-list.")
    if re.search(r"(^|/)chats(/|$)", bare, re.I):
        if write and any(m == method and rx.match(bare) for m, rx in _WRITE_ALLOWED):
            return                                  # an approved message to a person the user named
        if write or method != "GET" or not any(rx.match(bare) for rx in _CHAT_GET):
            raise PermissionError(f"Blocked Graph path {method} {bare}: chats are read-only (your own chat list and messages).")
        return
    if write:
        if not any(m == method and rx.match(bare) for m, rx in _WRITE_ALLOWED):
            raise PermissionError(f"Blocked Graph write {method} {bare}: not an allowed confirmed action.")
        return
    if method == "GET" and not bare.startswith(_GET_PREFIXES):
        raise PermissionError(f"Blocked Graph path {bare}: outside the read-only allow-list.")
    if method == "POST" and not any(p.match(bare) for p in _POST_ALLOWED):
        raise PermissionError(f"Blocked Graph POST {bare}: this phase is read-only.")
    if method not in ("GET", "POST"):
        raise PermissionError("This phase is read-only.")


def _opener():
    return urllib.request.build_opener(_StripAuthRedirectHandler())


def graph(actor_id: str, method: str, path: str, body: dict[str, Any] | None = None,
          raw: bytes | None = None, content_type: str = "application/octet-stream", write: bool = False) -> Any:
    """Call Microsoft Graph v1.0 as the signed-in user. Raises GraphError for API errors.
    `write=True` is reserved for confirmed actions and only allows the paths in _WRITE_ALLOWED."""
    if path.startswith("http"):
        if not path.startswith(GRAPH + "/"):
            raise PermissionError("Refusing to send the Microsoft token to a non-Graph URL.")
        path = path[len(GRAPH):]
    _check_path(method, path, write=write)
    bundle = current_session(actor_id)
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    ctype = content_type if raw is not None else "application/json"
    for attempt in range(3):
        token = _access_token(bundle)
        req = urllib.request.Request(f"{GRAPH}{path}", data=data, method=method, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/json",
            **({"Content-Type": ctype} if data is not None else {}),
        })
        try:
            with _opener().open(req, timeout=20) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503, 504) and attempt < 2:
                time.sleep(min(float(exc.headers.get("Retry-After") or 1 + attempt), 5))
                continue
            if exc.code == 401 and attempt == 0:
                bundle["expires_at"] = 0  # force one refresh
                continue
            try:
                err = json.loads(exc.read().decode("utf-8")).get("error", {})
            except Exception:
                err = {}
            raise GraphError(exc.code, str(err.get("code", "")), str(err.get("message", exc.reason))[:300]) from None
        except urllib.error.URLError as exc:
            if attempt < 2:
                continue
            raise GraphError(0, "unreachable", str(exc.reason)) from None
    raise GraphError(0, "retries_exhausted", path.split("?")[0])


def download_item(actor_id: str, drive_id: str, item_id: str, max_bytes: int) -> tuple[dict[str, Any], bytes]:
    """Fetch metadata, then the bytes. The pre-authenticated downloadUrl is fetched WITHOUT the Graph token;
    the /content fallback strips the token when Graph redirects to another host (SharePoint)."""
    d, i = graph_id(drive_id, "drive id"), graph_id(item_id, "item id")
    meta = graph(actor_id, "GET", f"/drives/{d}/items/{i}")
    size = int(meta.get("size") or 0)
    if "folder" in meta:
        raise ValueError("That item is a folder.")
    if size > max_bytes:
        raise ValueError(f"File is {size // 1048576} MB; the limit for in-app reading is {max_bytes // 1048576} MB.")
    url = meta.pop("@microsoft.graph.downloadUrl", "")
    if url:
        req = urllib.request.Request(url)  # pre-authenticated URL: no Authorization header
    else:
        req = urllib.request.Request(f"{GRAPH}/drives/{d}/items/{i}/content",
                                     headers={"Authorization": f"Bearer {_access_token(current_session(actor_id))}"})
    with _opener().open(req, timeout=30) as resp:
        payload = resp.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise ValueError("File exceeds the in-app reading limit.")
    return {k: v for k, v in meta.items() if not k.startswith("@")}, payload


def html_to_text(content: str) -> str:
    text = re.sub(r"<(br|/p|/div|/li)\s*/?>", "\n", content or "", flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(text)).strip()
