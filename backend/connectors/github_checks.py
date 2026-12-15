"""Deterministic pull-request checks (pure Python, zero network, zero LLM tokens).

Used by the live GitHub connector (webhook-triggered checks that post a commit status)
and by the GitHub Actions `thread-check` job. Inputs are real PR data fetched from GitHub.
"""

import fnmatch
import re
from typing import Any

SECRET_RE = re.compile(
    r"(api[_-]?key|password|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-/+]{8,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{40,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY",
    re.I,
)
REQ_LINK_RE = re.compile(r"\b(?:[A-Z]{2,6}-[A-Z]{2,6}-\d{3}|REQ-\d{3,})\b")
NUMERIC_KV_RE = re.compile(r"[\w.-]+:\s*-?\d+(\.\d+)?(\s*#.*)?")
CONFIG_GLOBS = ("config/*.yaml", "config/*.yml", "config/**/*.yaml", "config/**/*.yml")


def parse_codeowners(text: str) -> list[tuple[str, list[str]]]:
    """Parse a CODEOWNERS file into [(pattern, [owners])], last match wins (GitHub semantics)."""
    rules: list[tuple[str, list[str]]] = []
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2:
            rules.append((parts[0], parts[1:]))
    return rules


def _codeowners_match(pattern: str, path: str) -> bool:
    pat = pattern.lstrip("/")
    if pat.endswith("/"):
        return path.startswith(pat)
    if "/" not in pat:
        return fnmatch.fnmatch(path.rsplit("/", 1)[-1], pat) or fnmatch.fnmatch(path, f"*/{pat}") or fnmatch.fnmatch(path, pat)
    return fnmatch.fnmatch(path, pat) or path.startswith(pat.rstrip("*").rstrip("/") + "/")


def owners_for(paths: list[str], rules: list[tuple[str, list[str]]]) -> dict[str, list[str]]:
    """Map each changed path to its code owners (last matching rule wins)."""
    out: dict[str, list[str]] = {}
    for p in paths:
        owners: list[str] = []
        for pattern, rule_owners in rules:
            if _codeowners_match(pattern, p):
                owners = rule_owners
        out[p] = owners
    return out


def added_lines(patch: str | None) -> list[str]:
    """Lines added by a unified diff patch (GitHub `files[].patch`)."""
    return [ln[1:] for ln in (patch or "").splitlines() if ln.startswith("+") and not ln.startswith("+++")]


def is_config_file(path: str) -> bool:
    return any(fnmatch.fnmatch(path, g) for g in CONFIG_GLOBS)


def run_checks(
    title: str,
    body: str,
    head_ref: str,
    files: list[dict[str, Any]],
    config_contents: dict[str, str],
    codeowner_rules: list[tuple[str, list[str]]],
) -> list[dict[str, Any]]:
    """Run all deterministic checks. `files` is GitHub's PR files list; `config_contents` maps
    changed config paths to their content at the PR head SHA."""
    checks: list[dict[str, Any]] = []

    leaked = sorted({f["filename"] for f in files if any(SECRET_RE.search(ln) for ln in added_lines(f.get("patch")))})
    checks.append({
        "name": "secret-scan",
        "ok": not leaked,
        "detail": f"possible secret added in {', '.join(leaked)}" if leaked else "no secrets in added lines",
    })

    bad: list[str] = []
    for path, content in config_contents.items():
        for line in content.splitlines():
            s = line.strip()
            if s and not s.startswith("#") and not NUMERIC_KV_RE.fullmatch(s):
                bad.append(f"{path}: '{s[:60]}'")
    checks.append({
        "name": "config-format",
        "ok": not bad,
        "detail": "; ".join(bad[:5]) if bad else (f"{len(config_contents)} config file(s) numeric" if config_contents else "no config files changed"),
    })

    linked = sorted(set(REQ_LINK_RE.findall(f"{title}\n{body or ''}\n{head_ref}")))
    checks.append({
        "name": "requirement-link",
        "ok": bool(linked),
        "detail": f"links {', '.join(linked)}" if linked else "add a requirement ID (e.g. REQ-089) to the PR title, body or branch",
    })

    paths = [f["filename"] for f in files]
    mapping = owners_for(paths, codeowner_rules) if codeowner_rules else {}
    unowned = [p for p, o in mapping.items() if not o]
    owners = sorted({o for v in mapping.values() for o in v})
    checks.append({
        "name": "codeowners",
        "ok": bool(codeowner_rules) and not unowned,
        "detail": (
            "no CODEOWNERS file in repository"
            if not codeowner_rules
            else (f"no owner for {', '.join(unowned[:5])}" if unowned else f"review required from {', '.join(owners)}")
        ),
        "owners": owners,
    })
    return checks


def summarize(checks: list[dict[str, Any]]) -> tuple[str, str]:
    """-> (commit status state, short description <= 140 chars)."""
    failed = [c["name"] for c in checks if not c["ok"]]
    if failed:
        return "failure", f"Failed: {', '.join(failed)}"[:140]
    return "success", f"All {len(checks)} deterministic checks passed"[:140]
