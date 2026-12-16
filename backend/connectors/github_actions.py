"""GitHub reads and writes behind Cosmo's in-tool actions.

Reads (PR detail, failed-run diagnosis, file at a ref) feed the tool space and the assistant.
Writes are only ever called from `backend/core/actions.py` after the person has seen a preview
and confirmed it. Nothing here pushes to the default branch: code fixes always go to a new
`cosmo-fix/...` branch and a pull request.
"""

from __future__ import annotations

import base64
import difflib
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.connectors import github_client as gh
from backend.core.config import get_config

MAX_COMMENT = 10_000
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 10
FIX_PREFIX = "cosmo-fix/"
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")
_PATH_RE = re.compile(r"^(?!/)(?!.*\.\.)[A-Za-z0-9._/ -]{1,300}$")


class ActionError(ValueError):
    """A request the person can fix (bad input, stale state)."""


def _ok(code: int, res: Any, *expected: int) -> Any:
    if code not in expected:
        msg = res.get("message", "request failed") if isinstance(res, dict) else str(res)[:200]
        raise gh.GitHubError(code, msg)
    return res


def _num(value: Any, what: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ActionError(f"{what} must be a number") from None
    if n <= 0:
        raise ActionError(f"{what} must be positive")
    return n


def safe_branch(name: str) -> str:
    name = str(name or "").strip()
    if not _BRANCH_RE.match(name) or ".." in name or name.endswith((".lock", "/")) or "//" in name:
        raise ActionError("Invalid branch name")
    return name


def safe_path(path: str) -> str:
    path = str(path or "").strip()
    if not _PATH_RE.match(path):
        raise ActionError(f"Invalid file path: {path[:80]}")
    return path


# ---------------------------------------------------------------- reads

def pr_detail(number: Any) -> dict[str, Any]:
    n = _num(number, "PR number")
    pr = gh._get(f"/repos/{{repo}}/pulls/{n}", cache=False)
    files = gh._get(f"/repos/{{repo}}/pulls/{n}/files", {"per_page": 100}, cache=False)
    sha = pr["head"]["sha"]
    checks = gh._get(f"/repos/{{repo}}/commits/{sha}/check-runs", {"per_page": 50}, cache=False).get("check_runs", [])
    statuses = gh._get(f"/repos/{{repo}}/commits/{sha}/status", cache=False).get("statuses", [])
    reviews = gh._get(f"/repos/{{repo}}/pulls/{n}/reviews", {"per_page": 50}, cache=False)
    check_items = [
        {"name": c["name"], "status": c.get("status"), "conclusion": c.get("conclusion"), "url": c.get("html_url"),
         "run_id": _run_id_from_url(c.get("details_url") or c.get("html_url") or "")}
        for c in checks
    ] + [
        {"name": s["context"], "status": "completed", "conclusion": s["state"], "url": s.get("target_url"),
         "description": s.get("description"), "run_id": None}
        for s in statuses
    ]
    failing = [c for c in check_items if c["conclusion"] in ("failure", "error", "timed_out", "cancelled")]
    pending = [c for c in check_items if c["status"] != "completed" or c["conclusion"] in (None, "pending")]
    return {
        **gh._pr(pr),
        "body": pr.get("body") or "",
        "head_sha": sha,
        "head_ref": pr["head"]["ref"],
        "base_ref": pr["base"]["ref"],
        "draft": bool(pr.get("draft")),
        "mergeable": pr.get("mergeable"),
        "mergeable_state": pr.get("mergeable_state"),
        "files": [{"filename": f["filename"], "status": f["status"], "additions": f["additions"], "deletions": f["deletions"]}
                  for f in files],
        "checks": check_items,
        "checks_summary": {"total": len(check_items), "failing": len(failing), "pending": len(pending)},
        "reviews": [{"state": r["state"], "by": (r.get("user") or {}).get("login", ""), "submitted_at": r.get("submitted_at")}
                    for r in reviews],
    }


def _run_id_from_url(url: str) -> int | None:
    m = re.search(r"/actions/runs/(\d+)", url or "")
    return int(m.group(1)) if m else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - stdlib hook
        return None


def _job_log(job_id: int) -> str:
    """Job logs redirect to a short-lived pre-signed URL: fetch that WITHOUT the GitHub token."""
    cfg = get_config()
    url = f"{cfg.github_api_url.rstrip('/')}/repos/{cfg.github_repo}/actions/jobs/{int(job_id)}/logs"
    req = urllib.request.Request(url, headers=gh._headers())
    try:
        urllib.request.build_opener(_NoRedirect).open(req, timeout=15)
        return ""
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location")
        if e.code not in (301, 302, 303, 307, 308) or not loc:
            return ""
    with urllib.request.urlopen(urllib.request.Request(loc, headers={"User-Agent": "cosmo-agentic-os"}), timeout=20) as r:
        return r.read(2_000_000).decode("utf-8", errors="replace")


_ERR_RE = re.compile(r"(##\[error\]|Traceback|Error\b|Exception\b|FAIL\b|AssertionError|not found|No such file)", re.I)
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z ")

# Deterministic hints for failures we know (zero LLM tokens). The assistant can explain further.
_HINTS = (
    (re.compile(r"FileNotFoundError: .*No such file or directory: '([^']+)'"),
     "A file the step needs is missing from the repository: {0}. Add it (or a test fixture) or skip the step when it is absent."),
    (re.compile(r"ModuleNotFoundError: No module named '([^']+)'"),
     "Python package '{0}' is not installed in CI. Add it to requirements.txt."),
    (re.compile(r"assert (.+)$"),
     "A test assertion failed: `{0}`. Check whether the test still matches the current data and behaviour."),
    (re.compile(r"secret-scan.*FAIL|possible secret added", re.I),
     "Thread Check secret-scan flagged added lines. Check whether they are real secrets or code identifiers."),
    (re.compile(r"no CODEOWNERS file", re.I), "Add .github/CODEOWNERS so changed paths have reviewers."),
    (re.compile(r"add a requirement ID", re.I), "Put a requirement or CR ID (e.g. REQ-123) in the PR title or body."),
    (re.compile(r"npm ERR!|Type error:|error TS\d+", re.I), "The frontend build or type-check failed; see the error lines."),
)


def _excerpt(log: str, limit: int = 40) -> list[str]:
    lines = [_TS_RE.sub("", ln).rstrip() for ln in log.splitlines()]
    hits = [i for i, ln in enumerate(lines) if _ERR_RE.search(ln)]
    picked: list[int] = []
    for i in hits:
        for k in range(max(0, i - 3), min(len(lines), i + 3)):
            if k not in picked:
                picked.append(k)
        if len(picked) >= limit:
            break
    return [lines[k][:300] for k in picked[:limit]]


def run_detail(run_id: Any) -> dict[str, Any]:
    rid = _num(run_id, "run id")
    run = gh._get(f"/repos/{{repo}}/actions/runs/{rid}", cache=False)
    jobs = gh._get(f"/repos/{{repo}}/actions/runs/{rid}/jobs", {"per_page": 50}, cache=False).get("jobs", [])
    out_jobs = []
    hints: list[str] = []
    for j in jobs:
        failed_steps = [s["name"] for s in j.get("steps", []) if s.get("conclusion") == "failure"]
        excerpt: list[str] = []
        log_error = None
        if j.get("conclusion") == "failure":
            try:
                log = _job_log(j["id"])
                excerpt = _excerpt(log)
                for rx, text in _HINTS:
                    for ln in excerpt:
                        m = rx.search(ln)
                        if m:
                            hint = text.format(*(g.strip()[:160] for g in m.groups()))
                            if hint not in hints:
                                hints.append(hint)
                            break
            except Exception as e:  # logs are best-effort; the step names still explain a lot
                log_error = f"Could not read job log: {str(e)[:120]}"
        out_jobs.append({"id": j["id"], "name": j["name"], "conclusion": j.get("conclusion"), "url": j.get("html_url"),
                         "failed_steps": failed_steps, "excerpt": excerpt, "log_error": log_error})
    return {"run": gh._run(run), "jobs": out_jobs, "hints": hints[:8],
            "failed": run.get("conclusion") == "failure", "html_url": run.get("html_url")}


def file_at(path: str, ref: str | None = None) -> dict[str, Any]:
    p = safe_path(path)
    params = {"ref": safe_branch(ref)} if ref else None
    code, res = gh._call("GET", f"/repos/{{repo}}/contents/{urllib.parse.quote(p)}", params=params)
    if code == 404:
        return {"path": p, "exists": False, "content": "", "sha": None}
    res = _ok(code, res, 200)
    if isinstance(res, list) or res.get("type") != "file":
        raise ActionError("Path is a folder, not a file")
    if res.get("size", 0) > MAX_FILE_BYTES:
        raise ActionError("File is too large to edit here (512 KB max)")
    raw = base64.b64decode(res.get("content") or "")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ActionError("Binary files can't be edited here") from None
    return {"path": p, "exists": True, "content": text, "sha": res.get("sha")}


_PERM_ORDER = ("pull", "triage", "push", "maintain", "admin")
PERM_LABEL = {"pull": "read", "triage": "triage", "push": "write", "maintain": "maintain", "admin": "admin"}


def repo_permission() -> str | None:
    """Highest permission GitHub grants the connected token on the repository (GitHub decides, not Cosmo)."""
    perms = gh._get("/repos/{repo}").get("permissions") or {}
    best = None
    for level in _PERM_ORDER:
        if perms.get(level):
            best = level
    return best


def has_permission(needed: str) -> bool:
    have = repo_permission()
    return have is not None and _PERM_ORDER.index(have) >= _PERM_ORDER.index(needed)


def default_branch() -> str:
    return gh.repo_info().get("default_branch") or "main"


def branch_sha(branch: str) -> str | None:
    code, res = gh._call("GET", f"/repos/{{repo}}/git/ref/heads/{urllib.parse.quote(safe_branch(branch))}")
    if code == 404:
        return None
    return _ok(code, res, 200)["object"]["sha"]


def unified_diff(path: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                        fromfile=f"a/{path}", tofile=f"b/{path}", n=3))


# ---------------------------------------------------------------- writes (confirmed actions only)

def comment(number: int, body: str) -> dict[str, Any]:
    res = _ok(*gh._call("POST", f"/repos/{{repo}}/issues/{int(number)}/comments", body={"body": body}), 201)
    gh._invalidate()
    return {"url": res.get("html_url")}


def create_issue(title: str, body: str, labels: list[str]) -> dict[str, Any]:
    payload: dict[str, Any] = {"title": title, "body": body}
    if labels:
        payload["labels"] = labels
    code, res = gh._call("POST", "/repos/{repo}/issues", body=payload)
    if code == 422 and labels:
        payload.pop("labels")
        code, res = gh._call("POST", "/repos/{repo}/issues", body=payload)
    res = _ok(code, res, 201)
    gh._invalidate()
    return {"number": res["number"], "url": res.get("html_url")}


def set_issue_state(number: int, state: str, reason: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {"state": state}
    if state == "closed" and reason:
        body["state_reason"] = reason
    res = _ok(*gh._call("PATCH", f"/repos/{{repo}}/issues/{int(number)}", body=body), 200)
    gh._invalidate()
    return {"number": res["number"], "state": res["state"], "url": res.get("html_url")}


def pr_review(number: int, event: str, body: str, sha: str) -> dict[str, Any]:
    payload: dict[str, Any] = {"event": event, "commit_id": sha}
    if body:
        payload["body"] = body
    res = _ok(*gh._call("POST", f"/repos/{{repo}}/pulls/{int(number)}/reviews", body=payload), 200)
    gh._invalidate()
    return {"state": res.get("state"), "url": res.get("html_url")}


def pr_merge(number: int, sha: str, method: str) -> dict[str, Any]:
    # `sha` pins the merge to the head the person reviewed; GitHub refuses if the PR moved on.
    res = _ok(*gh._call("PUT", f"/repos/{{repo}}/pulls/{int(number)}/merge", body={"sha": sha, "merge_method": method}), 200)
    gh._invalidate()
    return {"merged": bool(res.get("merged")), "sha": res.get("sha"), "message": res.get("message")}


def rerun(run_id: int, failed_only: bool) -> dict[str, Any]:
    path = f"/repos/{{repo}}/actions/runs/{int(run_id)}/" + ("rerun-failed-jobs" if failed_only else "rerun")
    _ok(*gh._call("POST", path, body={}), 201)
    gh._invalidate()
    return {"run_id": int(run_id), "rerun": "failed jobs" if failed_only else "all jobs"}


def fix_pr(base: str, branch: str, title: str, body: str, edits: list[dict[str, str]], draft: bool = False) -> dict[str, Any]:
    """New branch from `base`, one commit per file, then a PR (a draft PR when `draft`). Never writes to `base` itself."""
    base_sha = branch_sha(base)
    if not base_sha:
        raise ActionError(f"Base branch {base} not found")
    if branch_sha(branch):
        raise ActionError(f"Branch {branch} already exists")
    _ok(*gh._call("POST", "/repos/{repo}/git/refs", body={"ref": f"refs/heads/{branch}", "sha": base_sha}), 201)
    for e in edits:
        current = file_at(e["path"], base)
        payload = {
            "message": f"{title}\n\nEdited in Cosmo ({e['path']})",
            "content": base64.b64encode(e["content"].encode("utf-8")).decode("ascii"),
            "branch": branch,
        }
        if current["sha"]:
            payload["sha"] = current["sha"]
        _ok(*gh._call("PUT", f"/repos/{{repo}}/contents/{urllib.parse.quote(e['path'])}", body=payload), 200, 201)
    pr = _ok(*gh._call("POST", "/repos/{repo}/pulls", body={"title": title, "head": branch, "base": base, "body": body, "draft": bool(draft)}), 201)
    gh._invalidate()
    return {"number": pr["number"], "url": pr.get("html_url"), "branch": branch, "draft": bool(pr.get("draft", draft))}
