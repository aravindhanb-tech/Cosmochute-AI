"""Layer 8: Agent2Agent (A2A 1.0) boundary for delegating scoped subtasks to external / vendor agents.

Published
  GET /.well-known/agent-card.json   signed Agent Card (A2A 1.0 path); /.well-known/agent.json serves the same card
  GET /.well-known/jwks.json         public key(s) that verify the card signature and our delegation grants
  POST /a2a                          JSON-RPC 2.0 (SendMessage, GetTask) for tasks that carry a grant we issued

Delegating out (delegate()):
  * only to peers listed in COSMO_A2A_PEERS (exact origins), whose own Agent Card must verify (unless explicitly relaxed)
  * the person must have delegated to that agent (relationship tuple user -> agent, policy layer), fail-closed
  * Restricted content never leaves (model.md); everything sent is scrubbed of secrets / personal data
  * auth is a short-lived, audience-bound, scoped grant (ES256 JWT) with a pseudonymous subject. No Microsoft, GitHub,
    GitLab or WayPoint token, and no Cosmo session token, is ever forwarded.

Coming in (handle_jsonrpc()): a peer may call back only with a grant we issued, only for READ tools named in its scope,
and every call still runs through gate.invoke (policy, audit, tracing).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[3]
CARD_PATH = "/.well-known/agent-card.json"
LEGACY_CARD_PATH = "/.well-known/agent.json"
JWKS_PATH = "/.well-known/jwks.json"
RPC_PATH = "/a2a"
ALG = "ES256"
GRANT_TTL_S = 300
_LOCK = threading.Lock()
_KEY: dict[str, Any] = {}


class A2AError(PermissionError):
    pass


# ---------------------------------------------------------------- keys

def _state() -> Path:
    p = Path(os.getenv("COSMO_A2A_DIR") or (ROOT / "state" / "a2a"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _private_key() -> Any:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    path = Path(os.getenv("COSMO_A2A_SIGNING_KEY_PATH") or (_state() / "signing_key.pem"))
    with _LOCK:
        if str(path) in _KEY:
            return _KEY[str(path)]
        if path.exists():
            key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        else:                                            # generated on first use; lives in state/, never in the repo
            key = ec.generate_private_key(ec.SECP256R1())
            path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        _KEY[str(path)] = key
        return key


def _b64(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes(32, "big")).rstrip(b"=").decode()


def public_jwk() -> dict[str, str]:
    pub = _private_key().public_key().public_numbers()
    jwk = {"kty": "EC", "crv": "P-256", "x": _b64(pub.x), "y": _b64(pub.y)}
    thumb = hashlib.sha256(json.dumps(jwk, sort_keys=True, separators=(",", ":")).encode()).digest()
    return {**jwk, "kid": base64.urlsafe_b64encode(thumb).rstrip(b"=").decode()[:16], "alg": ALG, "use": "sig"}


def jwks() -> dict[str, Any]:
    return {"keys": [public_jwk()]}


def base_url() -> str:
    url = (os.getenv("PUBLIC_APP_URL") or "").strip().rstrip("/")
    return url or "http://127.0.0.1:8010"


# ---------------------------------------------------------------- Agent Card

def _skills() -> list[Any]:
    from a2a.types import AgentSkill

    from backend.aios import gate
    from backend.aios.mcp import SERVERS, tools_for

    out = []
    for server in SERVERS:
        reads = [t for t in tools_for(server) if gate.REGISTRY[t].tier.value == "READ"]
        if not reads:
            continue
        app = server.removeprefix("mcp_").replace("_", " & ")
        out.append(AgentSkill(id=f"read.{server.removeprefix('mcp_')}", name=f"Read {app}",
                              description=f"Read-only lookups in {app} for a delegated, scoped task.",
                              tags=["read-only", app], input_modes=["application/json"], output_modes=["application/json"]))
    return out


def card(signed: bool = True) -> Any:
    from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentProvider

    c = AgentCard(
        name="Cosmo OS",
        description="Company engineering assistant. Delegates scoped, read-only subtasks; changes always need the person's own approval.",
        supported_interfaces=[AgentInterface(url=base_url() + RPC_PATH, protocol_binding="JSONRPC", protocol_version="1.0")],
        version=os.getenv("COSMO_VERSION", "1.0.0"),
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["application/json", "text/plain"], default_output_modes=["application/json"],
        skills=_skills())
    org = os.getenv("COSMO_ORG_NAME", "").strip()
    if org:
        c.provider.CopyFrom(AgentProvider(organization=org, url=base_url()))
    if signed:
        from a2a.utils.signing import create_agent_card_signer
        from cryptography.hazmat.primitives import serialization

        pem = _private_key().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        jwk = public_jwk()
        create_agent_card_signer(pem, {"kid": jwk["kid"], "alg": ALG, "jku": base_url() + JWKS_PATH, "typ": "JOSE"})(c)
    return c


def card_json(signed: bool = True) -> dict[str, Any]:
    from google.protobuf.json_format import MessageToDict

    return MessageToDict(card(signed))


def verify_card(card_dict: dict[str, Any], keys: dict[str, Any]) -> bool:
    """Verify an Agent Card's JWS signature with the given JWKS ({kid: jwk}). Raises on failure."""
    from a2a.types import AgentCard
    from a2a.utils.signing import create_signature_verifier
    from google.protobuf.json_format import ParseDict
    from jwt import PyJWK

    c = ParseDict(card_dict, AgentCard(), ignore_unknown_fields=True)

    def provider(kid: str | None, _jku: str | None) -> Any:
        if kid not in keys:
            raise A2AError("unknown signing key")
        return PyJWK(keys[kid])

    create_signature_verifier(provider, [ALG])(c)
    return True


# ---------------------------------------------------------------- grants (instead of user tokens)

def _grants() -> sqlite3.Connection:
    c = sqlite3.connect(str(_state() / "grants.db"))
    c.execute("create table if not exists grants (jti text primary key, actor_id text, peer text, scopes text, task_id text, "
              "exp real, used integer default 0)")
    return c


def _subject(principal: Any) -> str:
    salt = os.getenv("COSMO_A2A_SUBJECT_SALT") or public_jwk()["kid"]
    raw = (getattr(principal, "oid", "") or getattr(principal, "actor_id", "")).encode()
    return "anon:" + hmac.new(salt.encode(), raw, hashlib.sha256).hexdigest()[:20]


def issue_grant(principal: Any, peer: str, scopes: list[str], task_id: str) -> str:
    import jwt

    now = int(time.time())
    jti = uuid.uuid4().hex
    claims = {"iss": base_url(), "aud": _origin(peer), "sub": _subject(principal), "scope": " ".join(sorted(set(scopes))),
              "task_id": task_id, "iat": now, "nbf": now - 5, "exp": now + GRANT_TTL_S, "jti": jti}
    tok = jwt.encode(claims, _private_key(), algorithm=ALG, headers={"kid": public_jwk()["kid"]})
    with _LOCK, _grants() as c:
        c.execute("insert into grants values (?,?,?,?,?,?,0)", (jti, getattr(principal, "actor_id", ""), _origin(peer),
                                                             json.dumps(sorted(set(scopes))), task_id, now + GRANT_TTL_S))
    return tok


def check_grant(token: str) -> dict[str, Any]:
    """A grant we issued, still valid, for a peer we know. Returns its stored record."""
    import jwt

    try:
        claims = jwt.decode(token, _private_key().public_key(), algorithms=[ALG], issuer=base_url(),
                            options={"require": ["exp", "iat", "jti", "aud", "sub"], "verify_aud": False})
    except jwt.PyJWTError as e:
        raise A2AError(f"invalid grant ({type(e).__name__})") from None
    with _LOCK, _grants() as c:
        row = c.execute("select actor_id, peer, scopes, task_id, exp from grants where jti = ?", (claims["jti"],)).fetchone()
    if not row or row[1] != claims.get("aud") or row[1] not in peers():
        raise A2AError("unknown grant")
    return {"actor_id": row[0], "peer": row[1], "scopes": json.loads(row[2]), "task_id": row[3], "claims": claims}


# ---------------------------------------------------------------- outbound delegation

def _origin(url: str) -> str:
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}".lower()


def peers() -> set[str]:
    return {_origin(x.strip()) for x in (os.getenv("COSMO_A2A_PEERS") or "").split(",") if x.strip()}


def agent_ref(peer: str) -> str:
    return "a2a:" + urlparse(peer).netloc.lower()


def allow_delegation(principal: Any, peer: str) -> None:
    """The person's own decision to let Cosmo delegate to this agent (relationship tuple user -> agent)."""
    from backend.aios import policy

    policy.write_tuple(policy.user_ref(principal), "delegator", f"agent:{agent_ref(peer)}")


def _http(method: str, url: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
          timeout: float = 15.0) -> dict[str, Any]:
    import urllib.request

    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "A2A-Version": "1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310 - allow-listed peers only
        return json.loads(r.read().decode() or "{}")


def _peer_card(peer: str, keys: dict[str, Any] | None) -> dict[str, Any]:
    origin = _origin(peer)
    try:
        c = _http("GET", origin + CARD_PATH)
    except Exception:
        c = _http("GET", origin + LEGACY_CARD_PATH)
    require = (os.getenv("COSMO_A2A_REQUIRE_SIGNED_PEERS", "on").lower() not in ("off", "0", "false", "no"))
    if require:
        if not c.get("signatures"):
            raise A2AError("That agent's card isn't signed, so I won't delegate to it.")
        if keys is None:
            jku = ""
            try:
                prot = c["signatures"][0]["protected"]
                jku = json.loads(base64.urlsafe_b64decode(prot + "=" * (-len(prot) % 4))).get("jku", "")
            except Exception:
                pass
            if not jku or _origin(jku) != origin:             # keys must come from the agent's own origin
                raise A2AError("That agent's signing keys aren't published on its own site.")
            keys = {k["kid"]: k for k in _http("GET", jku).get("keys", [])}
        verify_card(c, keys)
    return c


def delegate(principal: Any, peer: str, *, skill: str, text: str = "", data: dict[str, Any] | None = None,
             scopes: list[str] | None = None, peer_keys: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send one scoped subtask to an allow-listed external agent. Returns the peer's task (scrubbed)."""
    from google.protobuf.json_format import MessageToDict
    from google.protobuf.struct_pb2 import Struct

    from a2a.types import Message, Part, Role, SendMessageRequest

    from backend.aios import observability as obs, policy
    from backend.aios.improvement import scrub
    from backend.aios.router import policy_classifier

    origin = _origin(peer)
    with obs.span("a2a.delegate", obs.AGENT, a2a__peer=origin, a2a__skill=skill) as sp:
        if origin not in peers():
            raise A2AError("That agent isn't on the approved list (COSMO_A2A_PEERS).")
        if not policy._stored(policy.user_ref(principal), "delegator", f"agent:{agent_ref(peer)}"):
            raise A2AError("You haven't allowed Cosmo to hand tasks to that agent.")
        payload = json.dumps({"text": text, "data": data or {}}, default=str)
        if policy_classifier.classify(payload, [], []).restricted:
            raise A2AError("That includes Restricted information, which stays on our own systems.")
        clean_text = scrub.scrub_text(text)
        clean_data = scrub.scrub(data or {}, restricted=False)
        _peer_card(peer, peer_keys)
        task_id = "T-" + uuid.uuid4().hex[:16]
        grant = issue_grant(principal, peer, scopes or [], task_id)
        parts = [Part(text=clean_text)] if clean_text else []
        if clean_data:
            st = Struct()
            st.update(clean_data)
            from google.protobuf.struct_pb2 import Value

            parts.append(Part(data=Value(struct_value=st)))
        msg = Message(message_id="M-" + uuid.uuid4().hex[:16], task_id=task_id, role=Role.ROLE_USER, parts=parts)
        msg.metadata.update({"skill": skill, "scope": sorted(set(scopes or []))})
        req = SendMessageRequest(message=msg)
        body = {"jsonrpc": "2.0", "id": task_id, "method": "SendMessage", "params": MessageToDict(req)}
        out = _http("POST", origin + RPC_PATH, body, headers={"Authorization": f"Bearer {grant}"})
        sp.set_attribute("a2a.task_id", task_id)
        try:
            from backend.core.store import append_audit

            append_audit(getattr(principal, "audit_id", ""), "a2a", "delegate", origin, "SENT", json.dumps({"skill": skill, "task": task_id}))
        except Exception:
            pass
        return scrub.scrub(out.get("result") or out, restricted=False)


# ---------------------------------------------------------------- inbound (peers calling back with our grant)

def handle_jsonrpc(body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    from backend.aios import gate, observability as obs, untrusted
    from backend.aios.improvement import scrub

    rid = body.get("id")

    def err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}

    auth = next((v for k, v in (headers or {}).items() if k.lower() == "authorization"), "")
    with obs.span("a2a.inbound", obs.AGENT, a2a__method=str(body.get("method", ""))):
        if not auth.lower().startswith("bearer "):
            return err(-32001, "A delegation grant is required.")
        try:
            g = check_grant(auth[7:].strip())
        except A2AError as e:
            return err(-32001, str(e))
        if body.get("method") != "SendMessage":
            return err(-32601, "Only SendMessage is available.")
        msg = (body.get("params") or {}).get("message") or {}
        call = next((p.get("data") for p in msg.get("parts") or [] if isinstance(p.get("data"), dict)), None) or {}
        tool = str(call.get("tool") or "")
        if tool not in g["scopes"]:
            return err(-32003, "That tool is outside this task's scope.")
        t = gate.REGISTRY.get(tool)
        if t is None or t.tier.value != "READ":
            return err(-32003, "Delegated tasks can only read.")
        try:
            out = gate.invoke(g["actor_id"], tool, dict(call.get("args") or {}), provenance=untrusted.MODEL)
        except PermissionError as e:
            return err(-32003, str(e))
        result = scrub.scrub(out.get("result") or {}, restricted=False)
        return {"jsonrpc": "2.0", "id": rid, "result": {"task": {
            "id": g["task_id"], "status": {"state": "TASK_STATE_COMPLETED" if out.get("status") == "ok" else "TASK_STATE_FAILED"},
            "artifacts": [{"artifactId": "A-" + uuid.uuid4().hex[:12], "parts": [{"data": result}]}]}}}
