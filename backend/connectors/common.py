"""Shared connector transport: Contract Envelopes, retries, idempotency keys, and safe redirect downloads."""
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.core.store import now


def make_contract_envelope(
    source: str,
    actor_id: str,
    project_scope: str,
    clearance_tier: str,
    resource_id: str,
    approval_required: bool,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Standard Layer-1 Contract Envelope shared across all live and local connectors."""
    return {
        "envelope_version": "1.0",
        "source": source,
        "actor_id": actor_id,
        "project_scope": project_scope,
        "clearance_tier": clearance_tier,
        "resource_id": resource_id,
        "approval_required": approval_required,
        "received_at": now(),
        "payload": payload or {},
    }


def idempotency_key(*parts: str) -> str:
    joined = "|".join(str(p or "") for p in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def http_json(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | bytes | None = None,
    timeout: float = 12.0,
    retries: int = 2,
) -> tuple[int, dict[str, Any] | str]:
    """Resilient JSON/form HTTP helper using standard library with transient 5xx/429 retry."""
    req_headers = {"Accept": "application/json", **(headers or {})}
    data: bytes | None = None
    if isinstance(body, dict):
        req_headers.setdefault("Content-Type", "application/json")
        data = json.dumps(body).encode("utf-8")
    elif isinstance(body, bytes):
        data = body

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return resp.status, json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    return resp.status, raw
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 502, 503, 504) and attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                last_err = exc
                continue
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} from {url}: {err_body[:240]}") from exc
        except Exception as exc:
            if attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                last_err = exc
                continue
            raise RuntimeError(f"Request failed for {url}: {exc}") from exc
    raise RuntimeError(f"Exhausted retries for {url}: {last_err}")


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent Graph Bearer tokens from forwarding across *.sharepoint.com download redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            orig_host = urllib.parse.urlparse(req.full_url).netloc.lower()
            next_host = urllib.parse.urlparse(newurl).netloc.lower()
            if orig_host != next_host:
                new_req.remove_header("Authorization")
        return new_req


def download_bytes_safe(url: str, bearer_token: str | None = None, timeout: float = 15.0) -> bytes:
    """Download remote file bytes while stripping Authorization header on cross-domain redirects."""
    opener = urllib.request.build_opener(_StripAuthRedirectHandler())
    req = urllib.request.Request(url)
    if bearer_token:
        req.add_header("Authorization", f"Bearer {bearer_token}")
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()
