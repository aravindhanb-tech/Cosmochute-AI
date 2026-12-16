import base64
import hashlib
import json
import time
import urllib.request
from typing import Any

from backend.core import auth, policy_gate
from backend.core.config import get_config
from backend.core.store import append_audit, get_db, users

_JWKS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def _fetch_microsoft_jwks(tenant_id: str) -> dict[str, Any]:
    now_ts = time.time()
    cached = _JWKS_CACHE.get(tenant_id)
    if cached and now_ts - cached[0] < 3600:
        return cached[1]
    url = f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        jwks = json.loads(resp.read().decode("utf-8"))
    _JWKS_CACHE[tenant_id] = (now_ts, jwks)
    return jwks


def _verify_rs256_with_jwks(token: str, tenant_id: str, client_id: str) -> dict[str, Any]:
    """Verify a Microsoft Entra ID RS256 JWT against Microsoft's public JWKS keys."""
    parts = token.split(".")
    if len(parts) != 3:
        raise PermissionError("Malformed Bearer JWT")
    header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
    claims = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
    sig = _b64url_decode(parts[2])

    if header.get("alg") != "RS256":
        raise PermissionError(f"Unsupported JWT algorithm: {header.get('alg')}")
    exp = float(claims.get("exp", 0))
    if exp <= time.time():
        raise PermissionError("Microsoft access/ID token has expired")
    aud = claims.get("aud")
    if client_id and aud not in (client_id, f"api://{client_id}"):
        raise PermissionError("Token audience mismatch for configured Microsoft Client ID")

    kid = header.get("kid")
    jwks = _fetch_microsoft_jwks(tenant_id)
    jwk = next((k for k in jwks.get("keys", []) if k.get("kid") == kid), None)
    if not jwk:
        raise PermissionError("Signing key (kid) not found in Microsoft JWKS")

    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except ImportError as exc:
        raise PermissionError("cryptography package required for RS256 JWKS verification in production mode") from exc

    n_int = int.from_bytes(_b64url_decode(jwk["n"]), "big")
    e_int = int.from_bytes(_b64url_decode(jwk["e"]), "big")
    pub_key = rsa.RSAPublicNumbers(e_int, n_int).public_key()
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    try:
        pub_key.verify(sig, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except Exception as exc:
        raise PermissionError("Invalid Microsoft JWT signature") from exc
    return claims


def map_claims_to_role(claims: dict[str, Any]) -> str:
    """Map verified Microsoft email / role claims to a DB-backed CosmoChute user_id (fail-closed)."""
    email = str(
        claims.get("preferred_username")
        or claims.get("upn")
        or claims.get("email")
        or claims.get("unique_name")
        or ""
    ).strip().lower()
    with get_db() as conn:
        if email:
            row = conn.execute("select user_id from auth_users where is_active = 1 and lower(email) = ?", (email,)).fetchone()
            if row:
                return row["user_id"]

    # Secondary match via Entra App Role claim
    roles = {str(r) for r in (claims.get("roles") or [])}
    for u in users():
        if u.get("entra_role") in roles:
            return u["user_id"]
    raise PermissionError(f"Fail-closed: Microsoft account '{email or 'unknown'}' is not mapped to any authorized project role")


def _require_live_microsoft_session(claims: dict[str, Any]) -> None:
    """One sign-in for the whole app: a token issued by Microsoft sign-in is valid only while that
    Microsoft session is alive, so tools never ask to sign in separately."""
    msid = claims.get("msid")
    if not msid:
        return
    from backend.connectors import ms_oauth

    if not ms_oauth.session_alive(msid):
        raise ms_oauth.MicrosoftNotConnected("Your Microsoft session has ended. Please sign in again.")


def resolve_actor_from_request(headers: dict[str, str] | Any, explicit_actor: str | None = None) -> str:
    """Resolve authenticated actor_id from Bearer token (enforced strictly when DEV_MOCK_AUTH=false)."""
    cfg = get_config()
    auth_header = ""
    if headers:
        for k, v in (headers.items() if hasattr(headers, "items") else []):
            if str(k).lower() == "authorization":
                auth_header = str(v).strip()
                break

    token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""

    if not cfg.dev_mock_auth:
        # Strict fail-closed mode: ignore client-supplied --role / ?user overrides unless backed by verified token
        if not token:
            append_audit(explicit_actor or "anonymous", "auth", "request_auth", "bearer", "DENY", "Missing Bearer token with DEV_MOCK_AUTH=false")
            raise PermissionError("Authentication required: provide verified Microsoft Bearer token")
        # Try Microsoft Entra ID RS256 JWT first if tenant configured
        if cfg.microsoft_tenant_id and token.count(".") == 2:
            claims = _verify_rs256_with_jwks(token, cfg.microsoft_tenant_id, cfg.microsoft_client_id)
            return map_claims_to_role(claims)
        # Try our signed HMAC session token issued after DB sign-in
        local_claims = auth.verify_token(token)
        if local_claims and local_claims.get("sub"):
            _require_live_microsoft_session(local_claims)
            policy_gate.resolve_identity(local_claims["sub"])
            return local_claims["sub"]
        raise PermissionError("Fail-closed: invalid or unverified Bearer token")

    # DEV_MOCK_AUTH=true path: verify token if supplied, else validate explicit actor_id against DB/users
    if token:
        local_claims = auth.verify_token(token)
        if local_claims and local_claims.get("sub"):
            _require_live_microsoft_session(local_claims)
            return local_claims["sub"]
    if explicit_actor:
        policy_gate.resolve_identity(explicit_actor)
        return explicit_actor
    raise PermissionError("Missing identity")
