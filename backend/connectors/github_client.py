"""Live GitHub connector (REST API v3). The single source-control integration for Cosmo.

Everything is read from the connected GitHub account at request time; nothing about the
repository, owner or token is hard-coded. Configuration (environment only):

    GITHUB_TOKEN           token for the connected account (fine-grained PAT, GitHub App token,
                           or the Actions-provided GITHUB_TOKEN)
    GITHUB_REPO            "owner/name"; falls back to GITHUB_REPOSITORY (set automatically
                           inside GitHub Actions)
    GITHUB_API_URL         API base, default https://api.github.com (set for GitHub Enterprise)
    GITHUB_WEBHOOK_SECRET  required to accept webhooks: unsigned deliveries are refused

When GitHub is not configured every call reports `configured: False` with the reason.
There is no simulated or sample fallback data.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import datetime as dt
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.connectors import github_checks
from backend.connectors.common import idempotency_key
from backend.core.config import get_config
from backend.core.dual_memory import record_live_event
from backend.core.store import append_audit, claim_event_idempotency, emit, primary_role_id, record_event_idempotency_result

STATUS_CONTEXT = "cosmo/thread-check"
PR_CHECK_ACTIONS = {"opened", "synchronize", "reopened", "edited", "ready_for_review"}
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 20.0


class GitHubNotConfigured(RuntimeError):
    pass


class GitHubError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub API HTTP {status}: {message}")
        self.status = status


# ---------------------------------------------------------------------------
# HTTP plumbing
# ---------------------------------------------------------------------------

def configured() -> bool:
    return get_config().github_live_configured


def _require() -> None:
    cfg = get_config()
    if not cfg.github_token:
        raise GitHubNotConfigured("GITHUB_TOKEN is not set")
    if not cfg.github_repo:
        raise GitHubNotConfigured("GITHUB_REPO (owner/name) is not set")


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {get_config().github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "cosmo-agentic-os",
    }


def _call(method: str, path: str, body: dict[str, Any] | None = None, params: dict[str, Any] | None = None,
          retries: int = 2) -> tuple[int, Any]:
    """Call the API. `path` starting with '/repos/{repo}' is expanded; returns (status, json)."""
    _require()
    cfg = get_config()
    path = path.replace("{repo}", cfg.github_repo)
    url = f"{cfg.github_api_url.rstrip('/')}{path}"
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = _headers()
    if data is not None:
        headers["Content-Type"] = "application/json"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 502, 503, 504) and attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            try:
                return exc.code, json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return exc.code, {"message": raw[:300]}
        except urllib.error.URLError as exc:
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise GitHubError(0, f"cannot reach {cfg.github_api_url}: {exc.reason}") from exc
    raise GitHubError(0, "retries exhausted")


def call_full(method: str, path: str, body: dict[str, Any] | None = None, params: dict[str, Any] | None = None
              ) -> tuple[int, Any, dict[str, str]]:
    """One API call with the response headers (for permission diagnostics). `path` is a full API path (no {repo})."""
    _require()
    cfg = get_config()
    url = f"{cfg.github_api_url.rstrip('/')}{path}"
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = _headers()
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw else {}), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in (exc.headers or {}).items()}
        try:
            return exc.code, (json.loads(raw) if raw else {}), hdrs
        except json.JSONDecodeError:
            return exc.code, {"message": raw[:300]}, hdrs
    except urllib.error.URLError as exc:
        raise GitHubError(0, f"cannot reach {cfg.github_api_url}: {exc.reason}") from exc


def _get(path: str, params: dict[str, Any] | None = None, cache: bool = True) -> Any:
    key = f"{get_config().github_repo}|{path}|{json.dumps(params or {}, sort_keys=True)}"
    hit = _CACHE.get(key)
    if cache and hit and hit[0] > time.time():
        return hit[1]
    status, res = _call("GET", path, params=params)
    if status != 200:
        raise GitHubError(status, (res or {}).get("message", "request failed") if isinstance(res, dict) else str(res)[:200])
    _CACHE[key] = (time.time() + _CACHE_TTL, res)
    return res


def _invalidate() -> None:
    _CACHE.clear()


def _envelope(fn, *args, **kwargs) -> dict[str, Any]:
    """Wrap a read so the API/UI always receives {configured, repo, items|data, error}."""
    cfg = get_config()
    try:
        out = fn(*args, **kwargs)
        return {"configured": True, "repo": cfg.github_repo, "error": None, **out}
    except GitHubNotConfigured as e:
        return {"configured": False, "repo": cfg.github_repo or None, "error": str(e), "items": []}
    except GitHubError as e:
        return {"configured": True, "repo": cfg.github_repo, "error": str(e), "items": []}


# ---------------------------------------------------------------------------
# Normalizers
# ---------------------------------------------------------------------------

def _pr(p: dict[str, Any]) -> dict[str, Any]:
    state = "merged" if p.get("merged_at") else p.get("state", "open")
    return {
        "number": p["number"],
        "title": p.get("title", ""),
        "state": state,
        "draft": bool(p.get("draft")),
        "author": (p.get("user") or {}).get("login"),
        "head_ref": (p.get("head") or {}).get("ref"),
        "head_sha": (p.get("head") or {}).get("sha"),
        "base_ref": (p.get("base") or {}).get("ref"),
        "body": p.get("body") or "",
        "labels": [lb.get("name") for lb in p.get("labels") or []],
        "requested_reviewers": [r.get("login") for r in p.get("requested_reviewers") or []],
        "created_at": p.get("created_at"),
        "updated_at": p.get("updated_at"),
        "merged_at": p.get("merged_at"),
        "html_url": p.get("html_url"),
    }


def _issue(i: dict[str, Any]) -> dict[str, Any]:
    return {
        "number": i["number"],
        "title": i.get("title", ""),
        "state": i.get("state"),
        "author": (i.get("user") or {}).get("login"),
        "body": i.get("body") or "",
        "labels": [lb.get("name") for lb in i.get("labels") or []],
        "assignees": [a.get("login") for a in i.get("assignees") or []],
        "comments": i.get("comments", 0),
        "created_at": i.get("created_at"),
        "updated_at": i.get("updated_at"),
        "html_url": i.get("html_url"),
    }


def _run(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "name": r.get("name") or r.get("display_title"),
        "title": r.get("display_title"),
        "workflow_path": r.get("path"),
        "event": r.get("event"),
        "status": r.get("status"),
        "conclusion": r.get("conclusion"),
        "branch": r.get("head_branch"),
        "head_sha": r.get("head_sha"),
        "run_number": r.get("run_number"),
        "actor": (r.get("actor") or {}).get("login"),
        "created_at": r.get("created_at"),
        "updated_at": r.get("updated_at"),
        "html_url": r.get("html_url"),
    }


# ---------------------------------------------------------------------------
# Reads (live data only)
# ---------------------------------------------------------------------------

def repo_info() -> dict[str, Any]:
    r = _get("/repos/{repo}")
    return {
        "full_name": r.get("full_name"),
        "owner": (r.get("owner") or {}).get("login"),
        "default_branch": r.get("default_branch"),
        "private": r.get("private"),
        "html_url": r.get("html_url"),
        "permissions": r.get("permissions") or {},
        "open_issues_count": r.get("open_issues_count"),
        "pushed_at": r.get("pushed_at"),
    }


def status() -> dict[str, Any]:
    """Connected account + repository + token capability probe."""
    cfg = get_config()
    if not configured():
        missing = [n for n, v in (("GITHUB_TOKEN", cfg.github_token), ("GITHUB_REPO", cfg.github_repo)) if not v]
        return {"ok": False, "configured": False, "repo": cfg.github_repo or None, "missing": missing,
                "webhook_secret_set": bool(cfg.github_webhook_secret)}
    try:
        info = repo_info()
        account = None
        st, me = _call("GET", "/user")
        if st == 200 and isinstance(me, dict):
            account = me.get("login")
        return {
            "ok": True,
            "configured": True,
            "account": account,
            "repo": info["full_name"],
            "default_branch": info["default_branch"],
            "private": info["private"],
            "html_url": info["html_url"],
            "permissions": info["permissions"],
            "webhook_secret_set": bool(cfg.github_webhook_secret),
        }
    except GitHubError as e:
        return {"ok": False, "configured": True, "repo": cfg.github_repo, "error": str(e),
                "webhook_secret_set": bool(cfg.github_webhook_secret)}


def _paged(path: str, params: dict[str, Any], max_pages: int = 10) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        batch = _get(path, {**params, "per_page": 100, "page": page})
        if not isinstance(batch, list):
            break
        out += batch
        if len(batch) < 100:
            break
    return out


def list_repos() -> dict[str, Any]:
    """Every repository the configured token can see: the token owner's own, collaborator and organization repos,
    plus the configured repository's owner (org or user). Deduplicated by full name."""
    _require()
    seen: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    sources = [("/user/repos", {"affiliation": "owner,collaborator,organization_member", "sort": "updated"})]
    owner = get_config().github_repo.split("/")[0] if "/" in get_config().github_repo else ""
    if owner:
        sources.append((f"/orgs/{urllib.parse.quote(owner)}/repos", {"type": "all", "sort": "updated"}))
    for path, params in sources:
        try:
            rows = _paged(path, params)
        except GitHubError as e:
            if path.startswith("/orgs/") and e.status == 404 and owner:      # the owner is a user, not an organization
                try:
                    rows = _paged(f"/users/{urllib.parse.quote(owner)}/repos", {"type": "owner", "sort": "updated"})
                except GitHubError as e2:
                    errors.append(str(e2))
                    continue
            elif path == "/user/repos":
                raise                                    # the token itself failed: report that, not an empty list
            else:
                errors.append(str(e))
                continue
        for r in rows:
            seen.setdefault(r.get("full_name", ""), {
                "full_name": r.get("full_name", ""), "name": r.get("name", ""), "owner": (r.get("owner") or {}).get("login", ""),
                "private": bool(r.get("private")), "archived": bool(r.get("archived")), "fork": bool(r.get("fork")),
                "default_branch": r.get("default_branch", ""), "language": r.get("language") or "",
                "updated_at": r.get("pushed_at") or r.get("updated_at") or "", "html_url": r.get("html_url", ""),
                "description": (r.get("description") or "")[:160]})
    repos = sorted(seen.values(), key=lambda r: r["updated_at"], reverse=True)
    return {"repos": repos, "total": len(repos), "errors": errors}


def list_pulls(state: str = "open", limit: int = 30) -> dict[str, Any]:
    return _envelope(lambda: {"items": [_pr(p) for p in _get("/repos/{repo}/pulls", {"state": state, "per_page": min(limit, 100), "sort": "updated", "direction": "desc"})]})


def list_issues(state: str = "open", limit: int = 30, fresh: bool = False) -> dict[str, Any]:
    def _inner() -> dict[str, Any]:
        raw = _get("/repos/{repo}/issues", {"state": state, "per_page": min(limit, 100), "sort": "updated", "direction": "desc"},
                   cache=not fresh)
        return {"items": [_issue(i) for i in raw if "pull_request" not in i]}
    return _envelope(_inner)


def _repo_of(i: dict[str, Any]) -> str:
    r = (i.get("repository") or {}).get("full_name")
    if r:
        return r
    m = re.search(r"/repos/([^/]+/[^/]+)/issues", i.get("url") or "") or re.search(r"github\.com/([^/]+/[^/]+)/issues", i.get("html_url") or "")
    return m.group(1) if m else ""


def account_issues(days: int = 7, state: str = "all", filter_: str = "all", limit: int = 50) -> dict[str, Any]:
    """Issues updated in the last `days` across every repository the token's account is involved with (created by,
    assigned to, mentioning or subscribed: GitHub's /issues), plus the configured repository, read live (never cached)."""
    def _inner() -> dict[str, Any]:
        since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max(1, min(days, 90)))).strftime("%Y-%m-%dT%H:%M:%SZ")
        q = {"state": state, "sort": "updated", "direction": "desc", "since": since, "per_page": min(limit, 100)}
        rows: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        try:
            for i in _get("/issues", {**q, "filter": filter_}, cache=False) or []:
                rows[i.get("html_url") or str(i.get("id"))] = i
        except GitHubError as e:
            errors.append(f"your account's issues couldn't be read ({e.status})")
        if get_config().github_repo:
            try:
                for i in _get("/repos/{repo}/issues", q, cache=False) or []:
                    rows.setdefault(i.get("html_url") or str(i.get("id")), i)
            except GitHubError as e:
                errors.append(f"{get_config().github_repo} couldn't be read ({e.status})")
        if errors and not rows:
            raise GitHubError(403, "; ".join(errors))
        items = [{**_issue(i), "repo": _repo_of(i)} for i in rows.values() if "pull_request" not in i]
        items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return {"items": items[:limit], "since": since, "partial": errors}
    return _envelope(_inner)


def list_workflow_runs(limit: int = 20, branch: str | None = None) -> dict[str, Any]:
    def _inner() -> dict[str, Any]:
        raw = _get("/repos/{repo}/actions/runs", {"per_page": min(limit, 100), "branch": branch})
        return {"items": [_run(r) for r in raw.get("workflow_runs", [])], "total_count": raw.get("total_count", 0)}
    return _envelope(_inner)


def list_workflows() -> dict[str, Any]:
    def _inner() -> dict[str, Any]:
        raw = _get("/repos/{repo}/actions/workflows")
        return {"items": [{"id": w["id"], "name": w.get("name"), "path": w.get("path"), "state": w.get("state"),
                           "html_url": w.get("html_url")} for w in raw.get("workflows", [])]}
    return _envelope(_inner)


def list_activity(limit: int = 30) -> dict[str, Any]:
    """Notifications for the connected account when the token allows (classic PAT with
    `notifications`), otherwise the repository's live event stream."""
    def _inner() -> dict[str, Any]:
        cfg = get_config()
        st, res = _call("GET", "/notifications", params={"all": "false", "per_page": min(limit, 50)})
        if st == 200 and isinstance(res, list):
            items = [{
                "id": n.get("id"),
                "kind": (n.get("subject") or {}).get("type"),
                "title": (n.get("subject") or {}).get("title"),
                "reason": n.get("reason"),
                "repo": (n.get("repository") or {}).get("full_name"),
                "unread": n.get("unread"),
                "updated_at": n.get("updated_at"),
            } for n in res if (n.get("repository") or {}).get("full_name", "").lower() == cfg.github_repo.lower()]
            return {"source": "notifications", "items": items}
        events = _get("/repos/{repo}/events", {"per_page": min(limit, 100)})
        items = [{
            "id": e.get("id"),
            "kind": e.get("type"),
            "title": _event_title(e),
            "actor": (e.get("actor") or {}).get("login"),
            "updated_at": e.get("created_at"),
        } for e in events]
        return {"source": "repo_events", "items": items}
    return _envelope(_inner)


def _event_title(e: dict[str, Any]) -> str:
    p = e.get("payload") or {}
    t = e.get("type", "")
    if t == "PushEvent":
        branch = str(p.get("ref", "")).replace("refs/heads/", "")
        count = p.get("size") or len(p.get("commits") or [])
        return f"pushed {count} commit(s) to {branch}" if count else f"pushed to {branch}"
    if t == "PullRequestEvent":
        pr = p.get("pull_request") or {}
        return f"{p.get('action')} PR #{pr.get('number')}: {pr.get('title', '')}"
    if t == "IssuesEvent":
        iss = p.get("issue") or {}
        return f"{p.get('action')} issue #{iss.get('number')}: {iss.get('title', '')}"
    if t == "IssueCommentEvent":
        return f"commented on #{(p.get('issue') or {}).get('number')}"
    if t == "CreateEvent":
        return f"created {p.get('ref_type')} {p.get('ref') or ''}".strip()
    return t


def read_file(path: str, ref: str | None = None) -> str | None:
    """Raw file text at `ref` (default branch when None); None if the file does not exist."""
    st, res = _call("GET", f"/repos/{{repo}}/contents/{urllib.parse.quote(path)}", params={"ref": ref})
    if st == 404:
        return None
    if st != 200 or not isinstance(res, dict):
        raise GitHubError(st, (res or {}).get("message", "read failed") if isinstance(res, dict) else "read failed")
    if res.get("encoding") == "base64":
        return base64.b64decode(res.get("content", "")).decode("utf-8", errors="replace")
    return res.get("content") or ""


def codeowners(ref: str | None = None) -> list[tuple[str, list[str]]]:
    """CODEOWNERS rules from the repository (GitHub's lookup order)."""
    for path in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
        text = read_file(path, ref)
        if text is not None:
            return github_checks.parse_codeowners(text)
    return []


def codeowners_view() -> dict[str, Any]:
    return _envelope(lambda: {"items": [{"pattern": p, "owners": o} for p, o in codeowners()]})


def find_values_in_default_branch(keys: list[str], max_files: int = 60) -> list[tuple[str, str]]:
    """Find `key:` definitions in config files on the default branch -> [(key, path)]."""
    if not keys or not configured():
        return []
    branch = repo_info()["default_branch"]
    tree = _get(f"/repos/{{repo}}/git/trees/{urllib.parse.quote(branch)}", {"recursive": "1"})
    paths = [t["path"] for t in tree.get("tree", []) if t.get("type") == "blob"
             and t["path"].lower().endswith((".yaml", ".yml", ".json", ".toml", ".ini", ".cfg"))
             and (t.get("size") or 0) < 200_000][:max_files]
    hits: list[tuple[str, str]] = []
    import re
    for path in paths:
        content = read_file(path, branch) or ""
        for key in keys:
            if re.search(rf"^\s*{re.escape(key)}\s*[:=]", content, re.M):
                hits.append((key, path))
    return hits


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------

def create_issue(ref_id: str, title: str, body: str, ev_hash: str, labels: list[str] | None = None) -> dict[str, Any]:
    payload = {
        "title": title,
        "body": f"{body}\n\nLinked CR/Ref: `{ref_id}`\nIdempotency: `{ev_hash[:12]}`\n\n_Opened by Cosmo AI Assistant._",
        "labels": labels or ["cosmo", "req-sync"],
    }
    code, res = _call("POST", "/repos/{repo}/issues", body=payload)
    if code == 422:
        # Labels may not exist in a fresh repo; retry without labels.
        payload.pop("labels", None)
        code, res = _call("POST", "/repos/{repo}/issues", body=payload)
    ok = code == 201 and isinstance(res, dict)
    append_audit("system", "github", "create_issue", ref_id, "ALLOW" if ok else "ERROR",
                 f"GitHub issue #{res.get('number')} for {ref_id}" if ok else f"GitHub issue failed (HTTP {code})")
    if ok:
        _invalidate()
        emit("github", f"GitHub issue #{res['number']} opened for {ref_id}: {title}", url=res.get("html_url"))
    return {"ok": ok, "http_status": code, "issue": _issue(res) if ok else None,
            "error": None if ok else (res or {}).get("message") if isinstance(res, dict) else str(res)}


def create_sync_issue(ref_id: str, title: str, description: str) -> dict[str, Any]:
    """Open a downstream sync issue exactly once per ref + repo. Fails closed (no local stand-in)
    when GitHub is not configured; the claim is only kept for a successful create."""
    cfg = get_config()
    if not configured():
        append_audit("system", "github", "create_issue", ref_id, "DENY", "GitHub not configured; sync issue not created")
        return {"ok": False, "deduplicated": False, "mode": "not_configured", "issue": None,
                "error": "GitHub is not configured (GITHUB_TOKEN / GITHUB_REPO)"}
    ev_hash = idempotency_key("github_issue", ref_id, cfg.github_repo)
    is_new, prior = claim_event_idempotency(ev_hash, "github", "create_issue")
    if not is_new:
        return {"ok": True, "deduplicated": True, "mode": "github_api", "issue": prior}
    try:
        res = create_issue(ref_id, title, description, ev_hash)
    except (GitHubError, GitHubNotConfigured) as e:
        res = {"ok": False, "error": str(e)}
    if res.get("ok"):
        record_event_idempotency_result(ev_hash, res["issue"])
    else:
        _release_claim(ev_hash)
    return {"ok": bool(res.get("ok")), "deduplicated": False, "mode": "github_api", "issue": res.get("issue"), "error": res.get("error")}


def _release_claim(ev_hash: str) -> None:
    """Drop a failed idempotency claim so a later retry can succeed."""
    from backend.core.store import get_db
    with get_db() as conn:
        conn.execute("delete from processed_events where event_hash = ?", (ev_hash,))
        conn.commit()


def comment(number: int, body: str) -> dict[str, Any]:
    code, res = _call("POST", f"/repos/{{repo}}/issues/{int(number)}/comments", body={"body": body})
    ok = code == 201
    append_audit("system", "github", "comment", f"github:#{number}", "ALLOW" if ok else "ERROR", f"HTTP {code}")
    return {"ok": ok, "http_status": code, "url": res.get("html_url") if ok and isinstance(res, dict) else None}


def post_commit_status(sha: str, state: str, description: str, target_url: str | None = None,
                       context: str = STATUS_CONTEXT) -> dict[str, Any]:
    code, res = _call("POST", f"/repos/{{repo}}/statuses/{sha}", body={
        "state": state, "description": description[:140], "context": context, "target_url": target_url,
    })
    ok = code == 201
    append_audit("system", "github", "commit_status", f"github:{sha[:12]}", "ALLOW" if ok else "ERROR",
                 f"{context}={state} ({description[:80]})" if ok else f"status post failed HTTP {code}: {(res or {}).get('message', '') if isinstance(res, dict) else ''}")
    return {"ok": ok, "http_status": code, "error": None if ok else (res or {}).get("message") if isinstance(res, dict) else str(res)}


# ---------------------------------------------------------------------------
# Deterministic PR checks (0 LLM tokens)
# ---------------------------------------------------------------------------

def run_pr_checks(number: int, post_status: bool = True) -> dict[str, Any]:
    """Fetch a live PR, run deterministic checks, optionally post `cosmo/thread-check`."""
    _require()
    pr = _get(f"/repos/{{repo}}/pulls/{int(number)}", cache=False)
    files = _get(f"/repos/{{repo}}/pulls/{int(number)}/files", {"per_page": 100}, cache=False)
    head_sha = pr["head"]["sha"]
    config_contents: dict[str, str] = {}
    for f in files:
        if f.get("status") != "removed" and github_checks.is_config_file(f["filename"]):
            config_contents[f["filename"]] = read_file(f["filename"], head_sha) or ""
    checks = github_checks.run_checks(
        title=pr.get("title", ""),
        body=pr.get("body") or "",
        head_ref=pr["head"]["ref"],
        files=files,
        config_contents=config_contents,
        codeowner_rules=codeowners(pr["base"]["ref"]),
    )
    state, desc = github_checks.summarize(checks)
    posted = post_commit_status(head_sha, state, desc, pr.get("html_url")) if post_status else None
    append_audit("system", "github", "pr_checks", f"github:PR#{number}", "ALLOW", f"{state}: {desc}")
    emit("github", f"PR #{number} deterministic checks: {state} ({desc})", url=pr.get("html_url"))
    return {"number": int(number), "head_sha": head_sha, "state": state, "description": desc,
            "checks": checks, "status_posted": posted, "html_url": pr.get("html_url")}


# ---------------------------------------------------------------------------
# Webhooks (fail closed)
# ---------------------------------------------------------------------------

def verify_signature(headers: dict[str, Any], raw_body: bytes) -> None:
    secret = get_config().github_webhook_secret
    if not secret:
        raise PermissionError("GitHub webhook refused: GITHUB_WEBHOOK_SECRET is not set (fail-closed)")
    hdr = {str(k).lower(): str(v).strip() for k, v in (headers.items() if hasattr(headers, "items") else [])}
    expected = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(hdr.get("x-hub-signature-256", ""), expected):
        raise PermissionError("Invalid X-Hub-Signature-256")


def handle_webhook(headers: dict[str, Any], raw_body: bytes) -> dict[str, Any]:
    """Verify signature, deduplicate on X-GitHub-Delivery, record to Live Context, and act:
    pull_request -> deterministic checks + commit status; workflow_run -> pipeline notification."""
    verify_signature(headers, raw_body)
    hdr = {str(k).lower(): str(v).strip() for k, v in (headers.items() if hasattr(headers, "items") else [])}
    event = hdr.get("x-github-event", "")
    delivery = hdr.get("x-github-delivery") or hashlib.sha256(raw_body).hexdigest()
    ev_hash = idempotency_key("github_webhook", delivery)
    is_new, prior = claim_event_idempotency(ev_hash, "github", event or "unknown")
    if not is_new:
        return {"ok": True, "deduplicated": True, "prior": prior}

    payload = json.loads(raw_body.decode("utf-8") or "{}")
    action = payload.get("action", "")
    _invalidate()
    result: dict[str, Any] = {"ok": True, "deduplicated": False, "event": event, "action": action}

    if event == "ping":
        result["ref"] = "ping"
    elif event == "pull_request":
        pr = payload.get("pull_request") or {}
        ref = f"PR#{pr.get('number')}"
        result["ref"] = ref
        emit("github", f"PR #{pr.get('number')} {action}: {pr.get('title', '')}", url=pr.get("html_url"))
        if action == "review_requested" and (payload.get("requested_reviewer") or {}).get("login"):
            from backend.aios import notifications

            notifications.push(f"github:{payload['requested_reviewer']['login']}", "git", "GitHub", f"PR #{pr.get('number')} {pr.get('title', '')}",
                               "Review requested", pr.get("html_url") or "", f"Show PR #{pr.get('number')} diff",
                               dedupe=f"github|review|{pr.get('number')}|{payload['requested_reviewer']['login']}|{pr.get('updated_at')}")
        if action in PR_CHECK_ACTIONS and configured():
            try:
                result["checks"] = run_pr_checks(int(pr["number"]))
            except (GitHubError, GitHubNotConfigured) as e:
                result["checks_error"] = str(e)
    elif event in ("issues", "issue_comment"):
        iss = payload.get("issue") or {}
        result["ref"] = f"#{iss.get('number')}"
        emit("github", f"Issue #{iss.get('number')} {action}: {iss.get('title', '')}", url=iss.get("html_url"))
        _invalidate()                                  # the next read sees the change, never a cached copy
        from backend.aios import notifications

        people = {(iss.get("user") or {}).get("login")} | {a.get("login") for a in iss.get("assignees") or []}
        repo = (payload.get("repository") or {}).get("full_name") or ""
        for who in sorted(x for x in people if x):
            notifications.push(f"github:{who}", "issue", "GitHub", f"Issue #{iss.get('number')} {iss.get('title', '')}",
                               f"{'Comment' if event == 'issue_comment' else str(action).capitalize()} · {repo}".strip(" ·"),
                               iss.get("html_url") or "", "Show my recently raised or updated GitHub issues",
                               dedupe=f"github|issue|{iss.get('html_url')}|{who}|{iss.get('updated_at')}|{action}")
    elif event == "workflow_run":
        run = payload.get("workflow_run") or {}
        result["ref"] = f"run:{run.get('id')}"
        result["pipeline"] = _notify_pipeline(run, action)
    elif event == "push":
        branch = str(payload.get("ref", "")).replace("refs/heads/", "")
        result["ref"] = f"push:{branch}@{str(payload.get('after', ''))[:7]}"
        emit("github", f"{len(payload.get('commits') or [])} commit(s) pushed to {branch} by {(payload.get('pusher') or {}).get('name', 'unknown')}")
    elif event == "deployment_status":
        ds = payload.get("deployment_status") or {}
        dep = payload.get("deployment") or {}
        result["ref"] = f"deploy:{dep.get('environment')}"
        emit("github", f"Deployment to {dep.get('environment')}: {ds.get('state')}", url=ds.get("target_url"))
    else:
        result["ref"] = event or "unknown"

    record_live_event(f"GH-{ev_hash[:8].upper()}", "github", event or "unknown", result["ref"],
                      {"action": action, "sender": (payload.get("sender") or {}).get("login")}, action or "received")
    record_event_idempotency_result(ev_hash, {"ref": result["ref"], "event": event})
    append_audit("system", "github", f"webhook_{event or 'unknown'}", f"github:{result['ref']}", "ALLOW",
                 f"GitHub {event} {action}".strip())
    return result


def _notify_pipeline(run: dict[str, Any], action: str) -> dict[str, Any]:
    """Pipeline update from a real workflow_run: activity feed always; Teams card on failure."""
    r = _run(run) if run.get("id") else {}
    label = f"{r.get('name')} #{r.get('run_number')} on {r.get('branch')}"
    if action == "completed":
        emit("github", f"Actions: {label} {r.get('conclusion')}", url=r.get("html_url"))
        if r.get("conclusion") == "failure" and r.get("actor"):
            from backend.aios import notifications

            notifications.push(f"github:{r['actor']}", "git", "GitHub", f"CI failed: {label}", f"on {r.get('branch')}",
                               r.get("html_url") or "", f"Diagnose run {r.get('id')}", dedupe=f"github|run|{r.get('id')}")
        if r.get("conclusion") in ("failure", "timed_out", "startup_failure"):
            from backend.connectors import ms_graph
            ms_graph.send_teams_card(
                team_space="space_systems_ai",
                title=f"GitHub Actions failed: {r.get('name')}",
                summary=f"{label} concluded {r.get('conclusion')}. {r.get('html_url') or ''}",
                action_ref={"type": "github_run", "id": str(r.get("id")), "url": r.get("html_url")},
                target_role=primary_role_id(),
            )
    else:
        emit("github", f"Actions: {label} {action or r.get('status')}", url=r.get("html_url"))
    return r


# ---------------------------------------------------------------------------
# API surface shared by the local server and the AWS Lambda handler
# ---------------------------------------------------------------------------

def _require_engineering(actor_id: str, action: str, resource: str) -> None:
    """GitHub access is fail-closed to roles holding the 'engineering' group."""
    from backend.core import policy_gate
    decision = policy_gate.authorize(actor_id, action, resource, required_group="engineering")
    if not decision.allowed:
        raise PermissionError(decision.reason)


API_GET: dict[str, Any] = {
    "/api/github/status": lambda q: status(),
    "/api/github/pulls": lambda q: list_pulls(q.get("state", "open"), int(q.get("limit", 30))),
    "/api/github/issues": lambda q: list_issues(q.get("state", "open"), int(q.get("limit", 30))),
    "/api/github/actions/runs": lambda q: list_workflow_runs(int(q.get("limit", 20)), q.get("branch") or None),
    "/api/github/actions/workflows": lambda q: list_workflows(),
    "/api/github/activity": lambda q: list_activity(int(q.get("limit", 30))),
    "/api/github/codeowners": lambda q: codeowners_view(),
    # Detail reads for in-tool actions (live; the assistant uses the same data to explain failures).
    "/api/github/pr": lambda q: _actions().pr_detail(q.get("number")),
    "/api/github/run": lambda q: _actions().run_detail(q.get("run_id")),
    "/api/github/file": lambda q: _actions().file_at(q.get("path", ""), q.get("ref") or None),
}


def _actions():
    from backend.connectors import github_actions

    return github_actions


def api_get(actor_id: str, path: str, q: dict[str, Any]) -> dict[str, Any]:
    _require_engineering(actor_id, "github_read", "github:repository")
    return API_GET[path](q)


def api_pr_check(actor_id: str, body: dict[str, Any]) -> dict[str, Any]:
    number = int(body["number"])
    _require_engineering(actor_id, "github_pr_check", f"github:PR#{number}")
    return run_pr_checks(number, post_status=bool(body.get("post_status", True)))
