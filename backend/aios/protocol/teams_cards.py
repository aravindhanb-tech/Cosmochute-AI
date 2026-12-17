"""Microsoft Teams Adaptive Cards for Studio summaries, live notifications and the two-step review of staged changes
(Inspect Diff -> Approve & Commit), using Universal Actions (Action.Execute, schema 1.5).

Per-person isolation:
  * an approval card's `refresh.userIds` holds only the requesting person's Entra object id, so only they get the
    actionable view; anyone else in the chat sees a read-only summary;
  * every invoke is checked again on the server: the caller's verified Entra object id must match the person who
    staged the change, otherwise nothing runs;
  * Approve & Commit appears only after Inspect Diff, and carries the inspected diff hash and idempotency key.
The invoke endpoint accepts only Bot Framework-signed requests for this app's bot (TEAMS_BOT_APP_ID); without that
setting it refuses (fail closed).
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.request
from typing import Any

SCHEMA = "http://adaptivecards.io/schemas/adaptive-card.json"
_DIFF_MAX = 2400


def _card(body: list[dict[str, Any]], actions: list[dict[str, Any]] | None = None, refresh: dict[str, Any] | None = None) -> dict[str, Any]:
    c: dict[str, Any] = {"type": "AdaptiveCard", "$schema": SCHEMA, "version": "1.5", "body": body}
    if actions:
        c["actions"] = actions
    if refresh:
        c["refresh"] = refresh
    return c


def _text(t: str, **kw: Any) -> dict[str, Any]:
    return {"type": "TextBlock", "text": str(t), "wrap": True, **kw}


def _app_link(path: str) -> list[dict[str, Any]]:
    base = (os.environ.get("PUBLIC_APP_URL") or "").rstrip("/")
    return [{"type": "Action.OpenUrl", "title": "Open in Cosmo", "url": f"{base}{path}"}] if base.startswith("https://") else []


def approval_card(appr: dict[str, Any], owner_oid: str, *, stage: str = "review", result: str = "") -> dict[str, Any]:
    """stage: review (only Inspect Diff) | inspected (diff + Approve & Commit / Dismiss) | done | readonly."""
    aid = appr["approval_id"]
    body = [_text(appr.get("title") or "A change is waiting for your review", size="Medium", weight="Bolder"),
            _text(f"{appr.get('tool', '')} · needs your approval" if stage in ("review", "inspected") else appr.get("tool", ""),
                  isSubtle=True, spacing="None")]
    if appr.get("target"):
        body.append(_text(f"Target: {appr['target']}"))
    for s in (appr.get("summary") or [])[:6]:
        line = f"{s[0]}: {s[1]}" if isinstance(s, (list, tuple)) and len(s) == 2 else str(s)
        body.append(_text(f"• {line}", spacing="Small"))
    for w in (appr.get("warnings") or [])[:3]:
        body.append(_text(f"⚠ {w}", color="Warning", spacing="Small"))
    data = {"approval_id": aid}
    actions: list[dict[str, Any]] = []
    if stage == "review":
        actions = [{"type": "Action.Execute", "verb": "inspect", "title": "Inspect Diff", "data": data}]
    elif stage == "inspected":
        diff = str(appr.get("diff") or "")
        body.append({"type": "Container", "style": "emphasis", "items": [
            _text(diff[:_DIFF_MAX] + ("\n…" if len(diff) > _DIFF_MAX else ""), fontType="Monospace", size="Small")]})
        actions = [{"type": "Action.Execute", "verb": "approve", "title": "Approve & Commit", "style": "positive",
                    "data": {**data, "diff_hash": appr.get("diff_hash", ""), "idem_key": appr.get("idem_key", "")}},
                   {"type": "Action.Execute", "verb": "reject", "title": "Dismiss", "style": "destructive", "data": data}]
    elif stage == "done":
        body.append(_text(result or "Done.", weight="Bolder", color="Good"))
    else:   # readonly: what everyone except the owner sees
        body.append(_text("Only the person who asked for this change can review it.", isSubtle=True))
    refresh = ({"action": {"type": "Action.Execute", "verb": "refresh", "title": "Refresh", "data": data}, "userIds": [owner_oid]}
               if owner_oid and stage in ("review", "inspected") else None)
    return _card(body, actions + _app_link("/"), refresh)


def studio_card(art: dict[str, Any]) -> dict[str, Any]:
    spec, kind = art.get("spec") or {}, art.get("type", "")
    noun = {"docs": "Doc", "slides": "Slides", "dashboard": "Dashboard", "web": "Web preview"}.get(kind, "Studio")
    body = [_text(art.get("title") or spec.get("title", ""), size="Medium", weight="Bolder"),
            _text(f"{noun} · version {art.get('version', 1)}", isSubtle=True, spacing="None")]
    if kind == "dashboard":
        body.append({"type": "ColumnSet", "columns": [{"type": "Column", "width": "auto", "items": [
            _text(str(t.get("value")), size="Large", weight="Bolder"), _text(str(t.get("label")), isSubtle=True, spacing="None")]}
            for t in (spec.get("tiles") or [])[:5]]})
    else:
        items = {"docs": [s.get("heading", "") for s in spec.get("sections") or []],
                 "slides": [s.get("title", "") for s in spec.get("slides") or []],
                 "web": [b.get("text", "") for b in spec.get("blocks") or [] if b.get("kind") == "heading"]}.get(kind, [])
        body += [_text(f"• {x}", spacing="Small") for x in items[:6] if x]
    return _card(body, _app_link(f"/?studio={art.get('artifact_id', '')}"))


def notification_card(n: dict[str, Any]) -> dict[str, Any]:
    body = [_text(n.get("title") or "Update", weight="Bolder"),
            _text(f"{n.get('source', '')} · {n.get('when', '')}".strip(" ·"), isSubtle=True, spacing="None")]
    if n.get("detail"):
        body.append(_text(n["detail"]))
    url = str(n.get("url") or "")
    return _card(body, [{"type": "Action.OpenUrl", "title": "Open", "url": url}] if url.startswith("https://") else None)


def _invoke_response(card: dict[str, Any]) -> dict[str, Any]:
    return {"statusCode": 200, "type": "application/vnd.microsoft.card.adaptive", "value": card}


def _message(text: str) -> dict[str, Any]:
    return {"statusCode": 200, "type": "application/vnd.microsoft.activity.message", "value": text}


def handle_invoke(activity: dict[str, Any], verified_oid: str) -> dict[str, Any]:
    """An adaptiveCard/action invoke from Teams. `verified_oid` comes from the verified Bot Framework request."""
    from backend.aios import gate, kernel

    if activity.get("name") != "adaptiveCard/action":
        return _message("Unsupported card action.")
    action = ((activity.get("value") or {}).get("action")) or {}
    verb, data = str(action.get("verb") or ""), action.get("data") or {}
    aid = str(data.get("approval_id") or "")
    caller = str(((activity.get("from") or {}).get("aadObjectId")) or "")
    if not verified_oid or caller != verified_oid:
        return _message("This action couldn't be verified.")
    try:
        row = gate._row(aid)
    except gate.GateDenied:
        return _message("That change no longer exists.")
    pub = gate._public(row)
    if row["principal_oid"] != verified_oid:
        return _invoke_response(approval_card(pub, "", stage="readonly"))      # someone else's change: never act
    actor = row["actor_id"]
    try:
        if verb == "refresh":
            stage = "inspected" if row["status"] == "inspected" else "review" if row["status"] == "staged" else "done"
            full = gate._public(row, with_diff=stage == "inspected")
            return _invoke_response(approval_card(full, verified_oid, stage=stage, result=row["status"].title()))
        if verb == "inspect":
            return _invoke_response(approval_card(gate.inspect(actor, aid), verified_oid, stage="inspected"))
        if verb == "approve":
            kernel.approve(actor, aid, str(data.get("idem_key") or ""), str(data.get("diff_hash") or ""))
            return _invoke_response(approval_card(gate._public(gate._row(aid)), verified_oid, stage="done", result="Approved and committed."))
        if verb == "reject":
            kernel.reject(actor, aid)
            return _invoke_response(approval_card(gate._public(gate._row(aid)), verified_oid, stage="done", result="Dismissed."))
    except gate.GateDenied as e:
        return _message(str(e))
    return _message("Unsupported card action.")


# ---------------------------------------------------------------- Bot Framework request verification

_OPENID = "https://login.botframework.com/v1/.well-known/openidconfiguration"
_KEYS: dict[str, Any] = {"at": 0.0, "keys": {}}


def _b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _jwks() -> dict[str, Any]:
    if time.time() - _KEYS["at"] > 3600 or not _KEYS["keys"]:
        with urllib.request.urlopen(_OPENID, timeout=5) as r:
            jwks_uri = json.load(r)["jwks_uri"]
        with urllib.request.urlopen(jwks_uri, timeout=5) as r:
            _KEYS["keys"] = {k["kid"]: k for k in json.load(r)["keys"]}
        _KEYS["at"] = time.time()
    return _KEYS["keys"]


def verify_bot_request(auth_header: str, keys: dict[str, Any] | None = None, now: float | None = None) -> dict[str, Any]:
    """Verify a Bot Framework bearer token (RS256, issuer, audience = our bot's app id, expiry). Raises PermissionError."""
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except ImportError as e:                       # can't verify: refuse
        raise PermissionError("Teams credentials couldn't be verified.") from e

    app_id = (os.environ.get("TEAMS_BOT_APP_ID") or "").strip()
    if not app_id:
        raise PermissionError("The Teams app isn't set up on this server.")
    if not (auth_header or "").startswith("Bearer "):
        raise PermissionError("Missing Teams credentials.")
    try:
        h64, p64, s64 = auth_header[7:].strip().split(".")
        head, claims = json.loads(_b64(h64)), json.loads(_b64(p64))
        if head.get("alg") != "RS256":
            raise ValueError("alg")
        jwk = (keys if keys is not None else _jwks()).get(head.get("kid"))
        if not jwk:
            raise ValueError("kid")
        pub = rsa.RSAPublicNumbers(int.from_bytes(_b64(jwk["e"]), "big"), int.from_bytes(_b64(jwk["n"]), "big")).public_key()
        pub.verify(_b64(s64), f"{h64}.{p64}".encode(), padding.PKCS1v15(), hashes.SHA256())
    except Exception as e:
        raise PermissionError("Teams credentials couldn't be verified.") from e
    t = now if now is not None else time.time()
    if claims.get("iss") != "https://api.botframework.com" or claims.get("aud") != app_id or not (claims.get("nbf", 0) - 300 <= t < claims.get("exp", 0) + 300):
        raise PermissionError("Teams credentials couldn't be verified.")
    return claims
