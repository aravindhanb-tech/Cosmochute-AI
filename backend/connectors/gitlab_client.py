"""GitLab connector (REST v4), normalized to the same shapes as the GitHub connector so the OS loop, the
ontology and the UI treat a merge request like a pull request.

Configuration (environment only; nothing is hard-coded):
  GITLAB_URL             https://gitlab.com or your self-managed instance (default https://gitlab.com)
  GITLAB_TOKEN           a personal / project access token (read_api for reads; api for drafts and merges)
  GITLAB_PROJECT         project path ("group/sub/project") or numeric id
  GITLAB_WEBHOOK_SECRET  optional: the secret token GitLab sends with webhooks

Permissions come from GitLab itself: the token's access level on the project (Reporter 20 reads,
Developer 30 pushes branches / opens merge requests, Maintainer 40 merges into protected branches).
Merging is a WRITE and only runs after Inspect Diff -> Approve and Commit in the Review and Approve card.
"""

from __future__ import annotations

import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.core.config import load_env

GUEST, REPORTER, DEVELOPER, MAINTAINER, OWNER = 10, 20, 30, 40, 50
ACCESS_LABEL = {0: "none", 10: "guest", 20: "reporter", 30: "developer", 40: "maintainer", 50: "owner"}
FIX_PREFIX = "cosmo-fix/"
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 30


class GitLabNotConfigured(RuntimeError):
    pass


class GitLabError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitLab {status}: {message}" if status else message)
        self.status = status


def _env(k: str, default: str = "") -> str:
    load_env()
    return os.environ.get(k, default).strip()


def base_url() -> str:
    return (_env("GITLAB_URL") or "https://gitlab.com").rstrip("/")


def project() -> str:
    return _env("GITLAB_PROJECT")


def configured() -> bool:
    return bool(_env("GITLAB_TOKEN") and project())


def _pid() -> str:
    if not configured():
        raise GitLabNotConfigured("GitLab isn't connected (GITLAB_TOKEN and GITLAB_PROJECT).")
    return urllib.parse.quote(project(), safe="")


def _call(method: str, path: str, body: dict[str, Any] | None = None, params: dict[str, Any] | None = None,
          raw: bool = False, retries: int = 2) -> tuple[int, Any]:
    """`path` may contain {project}; returns (status, json | text)."""
    path = path.replace("{project}", _pid())
    url = f"{base_url()}/api/v4{path}"
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"PRIVATE-TOKEN": _env("GITLAB_TOKEN"), "User-Agent": "cosmo-agentic-os", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                text = resp.read().decode("utf-8", errors="replace")
                return resp.status, (text if raw else (json.loads(text) if text else {}))
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 502, 503, 504) and attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            try:
                return exc.code, json.loads(text) if text else {}
            except json.JSONDecodeError:
                return exc.code, {"message": text[:300]}
        except urllib.error.URLError as exc:
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise GitLabError(0, f"cannot reach {base_url()}: {exc.reason}") from exc
    raise GitLabError(0, "retries exhausted")


def _msg(res: Any) -> str:
    if isinstance(res, dict):
        m = res.get("message") or res.get("error") or "request failed"
        return json.dumps(m)[:200] if not isinstance(m, str) else m[:200]
    return str(res)[:200]


def _get(path: str, params: dict[str, Any] | None = None, cache: bool = True) -> Any:
    key = f"{project()}|{path}|{json.dumps(params or {}, sort_keys=True)}"
    hit = _CACHE.get(key)
    if cache and hit and hit[0] > time.time():
        return hit[1]
    status, res = _call("GET", path, params=params)
    if status != 200:
        raise GitLabError(status, _msg(res))
    _CACHE[key] = (time.time() + _CACHE_TTL, res)
    return res


def _ok(status: int, res: Any, *expected: int) -> Any:
    if status not in expected:
        raise GitLabError(status, _msg(res))
    return res


def invalidate() -> None:
    _CACHE.clear()


# ---------------------------------------------------------------- normalized shapes (same keys as GitHub)

_STATE = {"opened": "open", "merged": "merged", "closed": "closed", "locked": "closed"}


def _mr(m: dict[str, Any]) -> dict[str, Any]:
    return {"provider": "gitlab", "number": m["iid"], "title": m.get("title", ""), "state": _STATE.get(m.get("state", ""), m.get("state", "")),
            "draft": bool(m.get("draft") or m.get("work_in_progress")), "author": (m.get("author") or {}).get("username"),
            "head_ref": m.get("source_branch"), "base_ref": m.get("target_branch"), "head_sha": m.get("sha") or "",
            "body": m.get("description") or "", "labels": list(m.get("labels") or []),
            "requested_reviewers": [r.get("username") for r in m.get("reviewers") or []],
            "assignees": [a.get("username") for a in m.get("assignees") or []],
            "ci": ((m.get("head_pipeline") or m.get("pipeline") or {}) or {}).get("status"),
            "created_at": m.get("created_at"), "updated_at": m.get("updated_at"), "merged_at": m.get("merged_at"),
            "html_url": m.get("web_url"), "merge_status": m.get("detailed_merge_status") or m.get("merge_status")}


def _issue(i: dict[str, Any]) -> dict[str, Any]:
    return {"provider": "gitlab", "number": i["iid"], "title": i.get("title", ""), "state": _STATE.get(i.get("state", ""), i.get("state")),
            "author": (i.get("author") or {}).get("username"), "body": i.get("description") or "", "labels": list(i.get("labels") or []),
            "assignees": [a.get("username") for a in i.get("assignees") or []], "comments": i.get("user_notes_count", 0),
            "created_at": i.get("created_at"), "updated_at": i.get("updated_at"), "html_url": i.get("web_url")}


def _pipeline(p: dict[str, Any]) -> dict[str, Any]:
    return {"provider": "gitlab", "id": p["id"], "status": p.get("status"), "ref": p.get("ref"), "head_sha": p.get("sha"),
            "source": p.get("source"), "created_at": p.get("created_at"), "updated_at": p.get("updated_at"), "html_url": p.get("web_url")}


def envelope(fn, *args, **kwargs) -> dict[str, Any]:
    try:
        return {"configured": True, "project": project(), "error": None, **fn(*args, **kwargs)}
    except GitLabNotConfigured as e:
        return {"configured": False, "project": project() or None, "error": str(e), "items": []}
    except GitLabError as e:
        return {"configured": True, "project": project(), "error": str(e), "items": []}


# ---------------------------------------------------------------- READ

def project_info() -> dict[str, Any]:
    p = _get("/projects/{project}")
    perms = p.get("permissions") or {}
    level = max(int((perms.get("project_access") or {}).get("access_level") or 0), int((perms.get("group_access") or {}).get("access_level") or 0))
    return {"id": p.get("id"), "path": p.get("path_with_namespace"), "default_branch": p.get("default_branch") or "main",
            "web_url": p.get("web_url"), "access_level": level, "access": ACCESS_LABEL.get(level, str(level))}


def access_level() -> int:
    try:
        return int(project_info()["access_level"])
    except (GitLabError, GitLabNotConfigured, KeyError):
        return 0


def has_access(level: int) -> bool:
    return access_level() >= level


def current_user() -> dict[str, Any]:
    u = _get("/user")
    return {"username": u.get("username"), "id": u.get("id")}


def list_merge_requests(state: str = "opened", limit: int = 30, **filters: Any) -> dict[str, Any]:
    st = {"open": "opened", "opened": "opened", "merged": "merged", "closed": "closed", "all": "all"}.get(state, "opened")
    res = _get("/projects/{project}/merge_requests", {"state": st, "per_page": min(limit, 100), "order_by": "updated_at", **filters})
    return {"items": [_mr(m) for m in res]}


def list_issues(state: str = "opened", limit: int = 30, **filters: Any) -> dict[str, Any]:
    st = {"open": "opened", "opened": "opened", "closed": "closed", "all": "all"}.get(state, "opened")
    res = _get("/projects/{project}/issues", {"state": st, "per_page": min(limit, 100), "order_by": "updated_at", **filters})
    return {"items": [_issue(i) for i in res]}


def issue(iid: int) -> dict[str, Any]:
    return _issue(_get(f"/projects/{{project}}/issues/{int(iid)}"))


def mr_detail(iid: int) -> dict[str, Any]:
    iid = int(iid)
    m = _get(f"/projects/{{project}}/merge_requests/{iid}", cache=False)
    ch = _get(f"/projects/{{project}}/merge_requests/{iid}/changes", cache=False)
    files = [{"filename": c.get("new_path") or c.get("old_path"), "status": "added" if c.get("new_file") else
              "removed" if c.get("deleted_file") else "renamed" if c.get("renamed_file") else "modified",
              "additions": sum(1 for ln in (c.get("diff") or "").splitlines() if ln.startswith("+") and not ln.startswith("+++")),
              "deletions": sum(1 for ln in (c.get("diff") or "").splitlines() if ln.startswith("-") and not ln.startswith("---")),
              "patch": (c.get("diff") or "")[:6000]} for c in ch.get("changes") or []]
    try:
        pipes = [_pipeline(p) for p in _get(f"/projects/{{project}}/merge_requests/{iid}/pipelines", cache=False)[:5]]
    except GitLabError:
        pipes = []
    return {"mr": _mr(m), "files": files, "pipelines": pipes}


def list_pipelines(limit: int = 20, ref: str | None = None) -> dict[str, Any]:
    res = _get("/projects/{project}/pipelines", {"per_page": min(limit, 100), "ref": ref, "order_by": "updated_at"})
    return {"items": [_pipeline(p) for p in res]}


def pipeline_detail(pid: int) -> dict[str, Any]:
    pid = int(pid)
    p = _pipeline(_get(f"/projects/{{project}}/pipelines/{pid}", cache=False))
    jobs = _get(f"/projects/{{project}}/pipelines/{pid}/jobs", {"per_page": 100}, cache=False)
    out = [{"id": j["id"], "name": j.get("name"), "stage": j.get("stage"), "status": j.get("status"), "html_url": j.get("web_url")}
           for j in jobs]
    failed = [j for j in out if j["status"] == "failed"][:3]
    for j in failed:
        status, text = _call("GET", f"/projects/{{project}}/jobs/{j['id']}/trace", raw=True)
        lines = [ln for ln in (text if status == 200 and isinstance(text, str) else "").splitlines() if ln.strip()]
        j["log_tail"] = lines[-30:]
    return {"pipeline": p, "jobs": out, "failed": failed}


# ---------------------------------------------------------------- DRAFT (branch + draft MR; never the target branch)

def _file_exists(path: str, ref: str) -> bool:
    status, _ = _call("GET", f"/projects/{{project}}/repository/files/{urllib.parse.quote(path, safe='')}", params={"ref": ref})
    return status == 200


def draft_fix_mr(base: str | None, branch: str, title: str, description: str, edits: list[dict[str, Any]]) -> dict[str, Any]:
    if not branch.startswith(FIX_PREFIX):
        raise ValueError(f"Draft fixes must use a {FIX_PREFIX}* branch.")
    if not has_access(DEVELOPER):
        raise PermissionError("Your GitLab access to this project can't push branches (needs Developer).")
    target = base or project_info()["default_branch"]
    st, res = _call("POST", "/projects/{project}/repository/branches", params={"branch": branch, "ref": target})
    if st not in (201, 400):           # 400: branch already exists -> reuse it
        raise GitLabError(st, _msg(res))
    actions = [{"action": "update" if _file_exists(e["path"], branch) else "create", "file_path": e["path"], "content": e["content"]}
               for e in edits]
    _ok(*_call("POST", "/projects/{project}/repository/commits",
               {"branch": branch, "commit_message": title[:200], "actions": actions}), 201)
    t = title if title.lower().startswith("draft:") else f"Draft: {title}"
    m = _ok(*_call("POST", "/projects/{project}/merge_requests",
                   {"source_branch": branch, "target_branch": target, "title": t[:250], "description": description[:60000],
                    "remove_source_branch": True}), 201)
    invalidate()
    return {"number": m["iid"], "url": m.get("web_url"), "branch": branch, "base": target}


# ---------------------------------------------------------------- WRITE (only via the approval card)

def merge_mr(iid: int, sha: str, squash: bool = True) -> dict[str, Any]:
    if not has_access(DEVELOPER):
        raise PermissionError("Your GitLab access to this project can't merge (needs Developer, or Maintainer for protected branches).")
    res = _ok(*_call("PUT", f"/projects/{{project}}/merge_requests/{int(iid)}/merge", {"sha": sha, "squash": bool(squash)}), 200)
    invalidate()
    return {"merged": res.get("state") == "merged", "number": int(iid), "sha": res.get("merge_commit_sha") or res.get("sha"),
            "url": res.get("web_url")}


def create_mr_discussion(iid: int, body: str) -> dict[str, Any]:
    """A new discussion thread on a merge request (POST /merge_requests/:iid/discussions)."""
    res = _ok(*_call("POST", f"/projects/{{project}}/merge_requests/{int(iid)}/discussions", {"body": body}, retries=0), 201)
    invalidate()
    notes = res.get("notes") or [{}]
    return {"discussion_id": res.get("id"), "note_id": notes[0].get("id"), "number": int(iid)}


def create_issue(title: str, description: str, labels: list[str] | None = None) -> dict[str, Any]:
    res = _ok(*_call("POST", "/projects/{project}/issues",
                     {"title": title, "description": description, "labels": ",".join(labels or [])}, retries=0), 201)
    invalidate()
    return {"number": res.get("iid"), "url": res.get("web_url"), "title": res.get("title")}


# ---------------------------------------------------------------- webhooks -> live notifications

def verify_webhook(headers: dict[str, Any]) -> bool:
    secret = _env("GITLAB_WEBHOOK_SECRET")
    got = str({k.lower(): v for k, v in headers.items()}.get("x-gitlab-token") or "")
    return bool(secret) and hmac.compare_digest(secret, got)


def webhook_event(payload: dict[str, Any]) -> dict[str, Any] | None:
    """A notification from a merge request, pipeline or issue webhook (None for other events)."""
    kind = payload.get("object_kind")
    attrs = payload.get("object_attributes") or {}
    ev = _webhook_event(kind, attrs, payload)
    if ev:
        people = {u.get("username") for u in (payload.get("reviewers") or []) + (payload.get("assignees") or []) if u.get("username")}
        if kind == "pipeline" and (payload.get("user") or {}).get("username"):
            people.add(payload["user"]["username"])
        ev["audience"] = sorted(people) or ["all"]
        ev["dedupe"] = f"gitlab|{kind}|{ev['ref']}|{attrs.get('action') or attrs.get('status')}|{attrs.get('updated_at') or attrs.get('finished_at') or ''}"
    return ev


def _webhook_event(kind: Any, attrs: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
    if kind == "merge_request":
        return {"source": "gitlab", "kind": "mr", "ref": str(attrs.get("iid")), "title": f"MR !{attrs.get('iid')} {attrs.get('action') or 'updated'}",
                "detail": attrs.get("title", ""), "url": attrs.get("url"), "prompt": f"Explain GitLab merge request !{attrs.get('iid')}"}
    if kind == "pipeline":
        st = attrs.get("status")
        if st not in ("failed", "success"):
            return None
        return {"source": "gitlab", "kind": "ci", "ref": str(attrs.get("id")), "title": f"Pipeline {st} on {attrs.get('ref')}",
                "detail": (payload.get("commit") or {}).get("title", ""), "url": attrs.get("url") or "",
                "prompt": f"Why did GitLab pipeline {attrs.get('id')} {st}?", "tone": "warn" if st == "failed" else "ok"}
    if kind == "issue":
        return {"source": "gitlab", "kind": "issue", "ref": str(attrs.get("iid")), "title": f"Issue #{attrs.get('iid')} {attrs.get('action') or 'updated'}",
                "detail": attrs.get("title", ""), "url": attrs.get("url"), "prompt": f"Explain GitLab issue #{attrs.get('iid')}"}
    return None


def activity() -> dict[str, Any]:
    """Recent merge requests, issues and pipelines in the connected project, newest first, each with its GitLab link."""
    if not configured():
        return {"app": "gitlab", "items": [], "connected": False,
                "skipped": ["GitLab isn't connected yet. Add your GitLab URL, project and token in the backend settings."]}
    items: list[dict[str, Any]] = []
    skipped: list[str] = []
    for label, fn, row in (
        ("Merge requests", lambda: list_merge_requests("all", 20)["items"],
         lambda m: {"kind": "Merge request", "title": f"!{m['number']} {m['title']}", "when": m.get("updated_at"),
                    "url": m.get("html_url"), "where": f"{m.get('state', '')} · {m.get('head_ref') or ''}".strip(" ·")}),
        ("Issues", lambda: list_issues("all", 20)["items"],
         lambda i: {"kind": "Issue", "title": f"#{i['number']} {i['title']}", "when": i.get("updated_at"), "url": i.get("html_url"),
                    "where": i.get("state", "")}),
        ("Pipelines", lambda: list_pipelines(15)["items"],
         lambda p: {"kind": "Pipeline", "title": f"Pipeline {p['id']} on {p.get('ref') or ''}".strip(), "when": p.get("updated_at"),
                    "url": p.get("html_url"), "where": p.get("status", "")}),
    ):
        try:
            items.extend(row(x) for x in fn())
        except Exception as e:                      # one section failing never hides the others
            skipped.append(f"{label}: GitLab did not answer ({type(e).__name__}).")
    items.sort(key=lambda r: str(r.get("when") or ""), reverse=True)
    return {"app": "gitlab", "items": items, "skipped": skipped, "connected": True, "project": project()}
