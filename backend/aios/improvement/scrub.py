"""Deterministic scrubbing for everything the improvement loop stores or exports.

`scrub(value)` replaces, in a fixed order: private keys, Authorization / Bearer headers, JWTs, provider API keys and
tokens, key=value secrets, credentials inside connection strings, the running server's own secret settings, emails and
phone numbers; values under secret-looking keys are replaced whole; long bodies of Restricted documents are dropped.
`leaks(text)` runs the detectors again on the result: the exporter drops any record where one still fires.
"""

from __future__ import annotations

import os
import re
from typing import Any

_ORDER: list[tuple[str, re.Pattern, str]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S), "[REDACTED_KEY]"),
    ("auth_header", re.compile(r"(?i)\b(?:proxy-)?authorization\b\s*[:=]\s*(?:bearer|basic|token|bot)?\s*[^\s,;\"']+"), "Authorization: [REDACTED]"),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [REDACTED]"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]{4,})?"), "[REDACTED_TOKEN]"),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_KEY]"),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED_TOKEN]"),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,}\b"), "[REDACTED_TOKEN]"),
    ("slack_token", re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}\b"), "[REDACTED_TOKEN]"),
    ("api_key", re.compile(r"\b(?:sk|rk|pk)[-_](?:live|test|proj|ant)?[-_]?[A-Za-z0-9]{20,}\b|\bAIza[0-9A-Za-z_\-]{30,}\b"), "[REDACTED_KEY]"),
    ("secret_assignment", re.compile(r"(?i)\b((?:api[_-]?key|secret|client[_-]?secret|access[_-]?key|token|password|passwd|pwd|session[_-]?secret)"
                                     r")\b(\s*[\"']?\s*[:=]\s*[\"']?)(?!\[REDACTED)([^\s\"',;}{]{4,})"), r"\1\2[REDACTED]"),
    ("url_credentials", re.compile(r"\b([a-z][a-z0-9+.-]*://)[^:/\s@]+:[^@\s/]+@", re.I), r"\1[REDACTED]@"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    ("phone", re.compile(r"(?<![\w/#.:-])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?)?\d{3,4}[\s.-]\d{3,4}(?:[\s.-]\d{2,4})?(?![\w/.:-])"), "[PHONE]"),
]
_SECRET_KEYS = re.compile(r"(?i)^(?:.*(?:token|secret|password|passwd|api[_-]?key|access[_-]?key|private[_-]?key|credential|cookie)"
                          r".*|authorization|auth|bearer|session|dsn)$")
_SAFE_KEYS = {"idem_key", "diff_hash", "subject_key", "pattern_key", "token_count", "tokens", "max_tokens", "context_tokens"}
_BODY_KEYS = {"body", "text", "content", "snippet", "points", "excerpt", "page_text", "raw", "document_text", "chunk"}
RESTRICTED_NOTE = "[restricted content omitted]"


def _env_secrets() -> list[str]:
    """This server's own secret settings: their values must never leave in a dataset."""
    out = []
    for k, v in os.environ.items():
        if re.search(r"(?i)secret|token|password|passwd|api_?key|access_?key|private_?key|dsn|credential|client_?secret", k):
            v = (v or "").strip()
            if len(v) >= 8 and v.lower() not in ("true", "false", "none", "null"):
                out.append(v)
    return sorted(set(out), key=len, reverse=True)


def scrub_text(text: str) -> str:
    t = str(text)
    for secret in _env_secrets():
        t = t.replace(secret, "[REDACTED]")
    for _name, rx, rep in _ORDER:
        t = rx.sub(rep, t)
    return t


def leaks(text: str) -> list[str]:
    """Detectors run after scrubbing: anything found means the record must not be written."""
    t = str(text)
    found = [name for name, rx, _ in _ORDER if name != "secret_assignment" and rx.search(t.replace("Authorization: [REDACTED]", "")
                                                                                         .replace("Bearer [REDACTED]", ""))]
    if re.search(r"(?i)\b(?:api[_-]?key|client[_-]?secret|password|passwd)\b\s*[\"']?\s*[:=]\s*[\"']?(?!\[REDACTED)[^\s\"',;}{]{4,}", t):
        found.append("secret_assignment")
    found += ["server_secret" for s in _env_secrets() if s in t][:1]
    return sorted(set(found))


def _restricted(text: str) -> bool:
    from backend.aios.router import policy_classifier

    try:
        return policy_classifier.classify(text, [], []).restricted
    except Exception:
        return True                                         # can't tell: treat as restricted


def scrub(value: Any, *, restricted: bool = False, _key: str = "") -> Any:
    """Scrub any JSON-like value. `restricted`: the record carries Restricted data, so document bodies are dropped."""
    if isinstance(value, dict):
        restricted = restricted or str(value.get("data_class") or "").lower() in ("restricted", "export_controlled", "itar", "cui")
        out = {}
        for k, v in value.items():
            ks = str(k)
            if ks not in _SAFE_KEYS and _SECRET_KEYS.match(ks) and v not in (None, "", [], {}):
                out[ks] = "[REDACTED]"
            elif ks in _BODY_KEYS and (restricted or (isinstance(v, str) and len(v) > 200 and _restricted(v))):
                out[ks] = RESTRICTED_NOTE
            else:
                out[ks] = scrub(v, restricted=restricted, _key=ks)
        return out
    if isinstance(value, (list, tuple)):
        return [scrub(v, restricted=restricted, _key=_key) for v in value]
    if isinstance(value, str):
        return scrub_text(value)
    return value
