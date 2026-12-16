"""GitHub issues and pull-request reviews: read live, and change them only through the two-step approval.

Reads: one issue with its latest comments; a pull request's reviews and requested reviewers.
Writes (each a preview + commit pair; nothing reaches GitHub until the person reviews the exact change and
approves it, once, by idempotency key):
  create an issue · edit / close / reopen / label / assign an issue · comment on an issue or PR ·
  submit a PR review (COMMENT, APPROVE, REQUEST_CHANGES).

Every repository, user and label comes from the request or from GitHub itself (the configured default repository
is only used when none is named). When GitHub refuses, the real status and reason are reported, including which
token permission GitHub says is needed; nothing is ever reported as done unless GitHub confirmed it."""

from __future__ import annotations

import re
from typing import Any

from backend.aios import untrusted
from backend.core.store import append_audit

_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_EVENTS = {"COMMENT", "APPROVE", "REQUEST_CHANGES"}
_NEEDS = {"issue": "Issues: Read and write", "pr": "Pull requests: Read and write"}


class GitHubWriteError(ValueError):
    """GitHub refused a change. The message says why, in plain words, with the HTTP status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _gh():
    from backend.connectors import github_client

    return github_client


def repo_of(args: dict[str, Any]) -> str:
    """owner/name from the request (a bare name is matched against the repositories the token can see)."""
    from backend.core.config import get_config

    gh = _gh()
    want = str(args.get("repo") or "").strip().strip("/")
    want = re.sub(r"^https?://github\.com/", "", want)
    if not want:
        repo = get_config().github_repo
        if not repo:
            raise ValueError("Name the repository (owner/name): no default GitHub repository is configured.")
        return repo
    if _REPO.match(want):
        return want
    names = [r for r in (gh.list_repos().get("items") or []) if str(r.get("name", "")).lower() == want.lower()]
    if len(names) == 1:
        return names[0]["full_name"]
    raise ValueError(f"I couldn't find a single repository called “{want}” that your GitHub token can see. "
                     "Give it as owner/name.")


def explain(status: int, res: Any, headers: dict[str, str], what: str, kind: str) -> str:
    """A GitHub error in plain words: what failed, the HTTP status, GitHub's own reason, and the permission it needs."""
    msg = (res or {}).get("message", "") if isinstance(res, dict) else str(res)[:200]
    details = "; ".join(str(e.get("message") or e.get("code") or e) for e in ((res or {}).get("errors") or []) if e) \
        if isinstance(res, dict) else ""
    need = headers.get("x-accepted-github-permissions", "")
    if status == 401:
        why = "the GitHub token is missing, expired or revoked"
    elif status == 403 and "rate limit" in msg.lower():
        why = "GitHub's rate limit was reached; try again in a few minutes"
    elif status == 403:
        why = (f"the GitHub token isn't allowed to do this (it needs the “{_NEEDS[kind]}” permission on this repository"
               + (f"; GitHub asks for {need}" if need else "") + ")")
    elif status == 404:
        why = "GitHub says it doesn't exist, or the token can't see this repository"
    elif status == 410:
        why = "issues are turned off for this repository"
    elif status == 422:
        why = "GitHub rejected the request" + (f": {details or msg}" if (details or msg) else "")
    else:
        why = "GitHub returned an error"
    tail = f" (GitHub: {msg})" if msg and status not in (422,) and msg.lower() not in why.lower() else ""
    return f"Couldn't {what}: {why}. HTTP {status}{tail}."


def _get(path: str, what: str, kind: str) -> Any:
    st, res, hdrs = _gh().call_full("GET", path)
    if st != 200:
        raise GitHubWriteError(st, explain(st, res, hdrs, what, kind))
    return res


def _send(method: str, path: str, body: dict[str, Any], ok: tuple[int, ...], what: str, kind: str, audit: tuple[Any, str, str]) -> Any:
    gh = _gh()
    st, res, hdrs = gh.call_full(method, path, body)
    who, action, target = audit
    if st not in ok:
        append_audit(who, "github", action, target, "ERROR", f"HTTP {st}: {str((res or {}).get('message', ''))[:120]}"
                     if isinstance(res, dict) else f"HTTP {st}")
        raise GitHubWriteError(st, explain(st, res, hdrs, what, kind))
    gh._invalidate()
    append_audit(who, "github", action, target, "ALLOW", f"HTTP {st}")
    return res


def _login() -> str:
    try:
        return str(_get("/user", "read your GitHub account", "issue").get("login") or "")
    except Exception:
        return ""


def _permissions(repo: str) -> dict[str, Any]:
    r = _get(f"/repos/{repo}", f"open {repo}", "issue")
    return {"perm": r.get("permissions") or {}, "has_issues": r.get("has_issues", True), "archived": r.get("archived", False),
            "private": r.get("private", False)}


def _issue_view(i: dict[str, Any], repo: str) -> dict[str, Any]:
    return {"number": i.get("number"), "title": i.get("title", ""), "state": i.get("state"), "state_reason": i.get("state_reason"),
            "author": (i.get("user") or {}).get("login"), "labels": [lb.get("name") for lb in i.get("labels") or []],
            "assignees": [a.get("login") for a in i.get("assignees") or []], "comments": i.get("comments", 0),
            "html_url": i.get("html_url"), "repo": repo, "is_pr": bool(i.get("pull_request")),
            "created_at": i.get("created_at"), "updated_at": i.get("updated_at"), "closed_at": i.get("closed_at")}


def _list(v: Any) -> list[str]:
    if v in (None, ""):
        return []
    items = v if isinstance(v, list) else re.split(r"\s*,\s*|\s+and\s+", str(v))
    return [str(x).strip().lstrip("@") for x in items if str(x).strip()]


# ---------------------------------------------------------------- reads

def issue_read(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    """One issue (or PR conversation) with its body and latest comments, read live."""
    repo, n = repo_of(args), int(args["number"])
    i = _get(f"/repos/{repo}/issues/{n}", f"read issue #{n} in {repo}", "issue")
    comments = _get(f"/repos/{repo}/issues/{n}/comments?per_page=100", f"read comments on #{n}", "issue") if i.get("comments") else []
    body = untrusted.scan(i.get("body") or "", f"github:{repo}#{n}")
    append_audit(ctx.principal.audit_id, "aios", "read:github_issue", f"github:{repo}#{n}", "ALLOW", f"{len(comments)} comment(s)")
    return {"issue": _issue_view(i, repo), "body": body.text[:3000], "body_flags": body.flags,
            "comments": [{"author": (c.get("user") or {}).get("login"), "when": c.get("created_at"),
                          "text": untrusted.scan(c.get("body") or "", f"github:{repo}#{n}:comment").text[:600]} for c in comments[-5:]]}


def pr_reviews(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Reviews submitted on a pull request, and who is still requested to review."""
    repo, n = repo_of(args), int(args["number"])
    pr = _get(f"/repos/{repo}/pulls/{n}", f"read PR #{n} in {repo}", "pr")
    reviews = _get(f"/repos/{repo}/pulls/{n}/reviews?per_page=100", f"read reviews on PR #{n}", "pr")
    req = _get(f"/repos/{repo}/pulls/{n}/requested_reviewers", f"read requested reviewers on PR #{n}", "pr")
    latest: dict[str, dict[str, Any]] = {}
    for r in reviews:
        who = (r.get("user") or {}).get("login") or ""
        if r.get("state") != "COMMENTED" or who not in latest:
            latest[who] = r
    append_audit(ctx.principal.audit_id, "aios", "read:github_pr_reviews", f"github:{repo}#{n}", "ALLOW", f"{len(reviews)} review(s)")
    return {"pr": {"number": n, "title": pr.get("title", ""), "state": "merged" if pr.get("merged") else pr.get("state"),
                   "author": (pr.get("user") or {}).get("login"), "html_url": pr.get("html_url"), "repo": repo,
                   "draft": pr.get("draft", False)},
            "reviews": [{"reviewer": (r.get("user") or {}).get("login"), "state": r.get("state"), "when": r.get("submitted_at"),
                         "text": untrusted.scan(r.get("body") or "", f"github:{repo}#{n}:review").text[:400]} for r in reviews[-10:]],
            "verdicts": {k: v.get("state") for k, v in latest.items() if k},
            "requested": [u.get("login") for u in (req or {}).get("users") or []] + [t.get("name") for t in (req or {}).get("teams") or []]}


# ---------------------------------------------------------------- create an issue

def create_issue_preview(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    repo = repo_of(p)
    p["repo"] = repo
    title = str(p.get("title") or "").strip()
    base = {"title": f"Create a GitHub issue in {repo}", "target": f"GitHub · {repo}", "summary": []}
    if not title:
        return {**base, "blocked": "Tell me the issue title (for example: create an issue titled “Login times out”)."}
    rp = _permissions(repo)
    if rp["archived"]:
        return {**base, "blocked": f"{repo} is archived, so new issues can't be opened."}
    if not rp["has_issues"]:
        return {**base, "blocked": f"Issues are turned off for {repo}."}
    labels, assignees = _list(p.get("labels")), _list(p.get("assignees"))
    body = str(p.get("body") or "").strip()
    warn = []
    if (labels or assignees) and not (rp["perm"].get("triage") or rp["perm"].get("push")):
        warn.append("Your access to this repository may not allow setting labels or assignees; GitHub will drop them.")
    diff = "\n".join([f"+ title: {title}"] + [f"+ body: {line}" for line in (body or "(empty)").splitlines()[:40]]
                     + ([f"+ labels: {', '.join(labels)}"] if labels else []) + ([f"+ assignees: {', '.join(assignees)}"] if assignees else []))
    return {**base, "summary": [["Title", title], ["Repository", repo]] + ([["Labels", ", ".join(labels)]] if labels else [])
            + ([["Assignees", ", ".join(assignees)]] if assignees else []), "diff": diff, "warnings": warn}


def create_issue_commit(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    repo = repo_of(p)
    body = {"title": str(p["title"]).strip(), "body": str(p.get("body") or "").strip()}
    if _list(p.get("labels")):
        body["labels"] = _list(p.get("labels"))
    if _list(p.get("assignees")):
        body["assignees"] = _list(p.get("assignees"))
    res = _send("POST", f"/repos/{repo}/issues", body, (201,), f"create the issue in {repo}", "issue",
                (ctx.principal.audit_id, "create_issue", f"github:{repo}"))
    _notify(repo, res, "opened")
    return {"done": "created", "issue": _issue_view(res, repo)}


# ---------------------------------------------------------------- edit / close / reopen an issue

def _issue_changes(cur: dict[str, Any], p: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    body: dict[str, Any] = {}
    diff: list[str] = []
    if p.get("title") and str(p["title"]).strip() != cur.get("title"):
        body["title"] = str(p["title"]).strip()
        diff += [f"- title: {cur.get('title')}", f"+ title: {body['title']}"]
    if p.get("body") is not None and str(p.get("body")).strip() and str(p["body"]).strip() != (cur.get("body") or "").strip():
        body["body"] = str(p["body"]).strip()
        diff += [f"- body: {line}" for line in (cur.get("body") or "(empty)").splitlines()[:20]]
        diff += [f"+ body: {line}" for line in body["body"].splitlines()[:40]]
    want = str(p.get("state") or "").lower()
    if want in ("open", "closed") and want != cur.get("state"):
        body["state"] = want
        if want == "closed":
            body["state_reason"] = "not_planned" if str(p.get("state_reason") or "") == "not_planned" else "completed"
        diff += [f"- state: {cur.get('state')}", f"+ state: {want}" + (f" ({body['state_reason'].replace('_', ' ')})" if want == "closed" else "")]
    have = [lb.get("name") for lb in cur.get("labels") or []]
    add, remove = _list(p.get("add_labels") or p.get("labels")), _list(p.get("remove_labels"))
    if add or remove:
        new = [x for x in have if x not in remove] + [x for x in add if x not in have]
        if new != have:
            body["labels"] = new
            diff += [f"- labels: {', '.join(have) or '(none)'}", f"+ labels: {', '.join(new) or '(none)'}"]
    who = [a.get("login") for a in cur.get("assignees") or []]
    if p.get("assignees") is not None and _list(p.get("assignees")) and sorted(_list(p["assignees"])) != sorted(who):
        body["assignees"] = _list(p["assignees"])
        diff += [f"- assignees: {', '.join(who) or '(none)'}", f"+ assignees: {', '.join(body['assignees'])}"]
    return body, diff


def update_issue_preview(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    repo, n = repo_of(p), int(p["number"])
    p["repo"] = repo
    cur = _get(f"/repos/{repo}/issues/{n}", f"read issue #{n} in {repo}", "issue")
    kind = "pull request" if cur.get("pull_request") else "issue"
    base = {"title": f"Update {kind} #{n} in {repo}: {cur.get('title', '')}", "target": f"GitHub · {repo}#{n}", "summary": []}
    body, diff = _issue_changes(cur, p)
    comment = str(p.get("comment") or "").strip()
    if comment:
        diff += [f"+ comment: {line}" for line in comment.splitlines()[:40]]
    if not body and not comment:
        state = cur.get("state")
        if str(p.get("state") or "").lower() == state:
            return {**base, "blocked": f"{kind.capitalize()} #{n} is already {state}."}
        return {**base, "blocked": "Tell me what to change (title, description, labels, assignees, close or reopen, or a comment)."}
    rp = _permissions(repo)
    me = _login()
    author = (cur.get("user") or {}).get("login")
    if set(body) - {"title", "body", "state", "state_reason"} and not (rp["perm"].get("triage") or rp["perm"].get("push")):
        return {**base, "blocked": f"Changing labels or assignees on {repo} needs triage or write access, which your GitHub "
                                   "account doesn't have there."}
    if set(body) & {"title", "body", "state"} and author != me and not (rp["perm"].get("triage") or rp["perm"].get("push")):
        return {**base, "blocked": f"Only the author or someone with triage / write access to {repo} can edit or close this {kind}."}
    summary = [[kind.capitalize(), f"#{n} {cur.get('title', '')}"], ["Repository", repo]]
    if body.get("state"):
        summary.append(["Change", ("Close it" + (" as not planned" if body.get("state_reason") == "not_planned" else " as completed"))
                        if body["state"] == "closed" else "Reopen it"])
    if set(body) - {"state", "state_reason"}:
        summary.append(["Edits", ", ".join(sorted(set(body) - {"state", "state_reason"}))])
    if comment:
        summary.append(["Comment", comment[:120] + ("…" if len(comment) > 120 else "")])
    return {**base, "summary": summary, "diff": "\n".join(diff), "current_state": cur.get("state")}


def update_issue_commit(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    repo, n = repo_of(p), int(p["number"])
    cur = _get(f"/repos/{repo}/issues/{n}", f"read issue #{n} in {repo}", "issue")
    body, _diff = _issue_changes(cur, p)
    out: dict[str, Any] = {"done": "updated", "repo": repo, "number": n}
    comment = str(p.get("comment") or "").strip()
    if comment:            # comment first, so a closing note sits above the "closed" event
        c = _send("POST", f"/repos/{repo}/issues/{n}/comments", {"body": comment}, (201,), f"comment on #{n} in {repo}", "issue",
                  (ctx.principal.audit_id, "comment_issue", f"github:{repo}#{n}"))
        out["comment_url"] = c.get("html_url")
    if body:
        res = _send("PATCH", f"/repos/{repo}/issues/{n}", body, (200,), f"update #{n} in {repo}", "issue",
                    (ctx.principal.audit_id, "update_issue", f"github:{repo}#{n}"))
        out["issue"] = _issue_view(res, repo)
        _notify(repo, res, "closed" if body.get("state") == "closed" else "reopened" if body.get("state") == "open" else "edited")
    else:
        out["issue"] = _issue_view(cur, repo)
    out["changed"] = sorted(body) + (["comment"] if comment else [])
    return out


# ---------------------------------------------------------------- comment on an issue or PR

def comment_preview(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    repo, n = repo_of(p), int(p["number"])
    p["repo"] = repo
    text = str(p.get("body") or "").strip()
    cur = _get(f"/repos/{repo}/issues/{n}", f"read #{n} in {repo}", "issue")
    kind = "pull request" if cur.get("pull_request") else "issue"
    base = {"title": f"Comment on {kind} #{n} in {repo}: {cur.get('title', '')}", "target": f"GitHub · {repo}#{n}", "summary": []}
    if not text:
        return {**base, "blocked": "Tell me what the comment should say."}
    if cur.get("locked"):
        return {**base, "blocked": f"The conversation on #{n} is locked."}
    return {**base, "summary": [[kind.capitalize(), f"#{n} {cur.get('title', '')}"], ["Repository", repo]],
            "diff": "\n".join(f"+ {line}" for line in text.splitlines()[:60])}


def comment_commit(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    repo, n = repo_of(p), int(p["number"])
    c = _send("POST", f"/repos/{repo}/issues/{n}/comments", {"body": str(p["body"]).strip()}, (201,), f"comment on #{n} in {repo}",
              "issue", (ctx.principal.audit_id, "comment_issue", f"github:{repo}#{n}"))
    return {"done": "commented", "repo": repo, "number": n, "comment_url": c.get("html_url")}


# ---------------------------------------------------------------- submit a pull-request review

def review_preview(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    repo, n = repo_of(p), int(p["number"])
    p["repo"] = repo
    event = str(p.get("event") or "COMMENT").upper().replace(" ", "_")
    p["event"] = event
    text = str(p.get("body") or "").strip()
    pr = _get(f"/repos/{repo}/pulls/{n}", f"read PR #{n} in {repo}", "pr")
    verb = {"APPROVE": "Approve", "REQUEST_CHANGES": "Request changes on", "COMMENT": "Review"}.get(event, "Review")
    base = {"title": f"{verb} PR #{n} in {repo}: {pr.get('title', '')}", "target": f"GitHub · {repo}#{n}", "summary": []}
    if event not in _EVENTS:
        return {**base, "blocked": "A review is either a comment, an approval, or a request for changes."}
    if pr.get("merged") or pr.get("state") != "open":
        return {**base, "blocked": f"PR #{n} is {'merged' if pr.get('merged') else 'closed'}, so it can't be reviewed."}
    if event in ("COMMENT", "REQUEST_CHANGES") and not text:
        return {**base, "blocked": "Tell me what the review should say (GitHub needs text for a comment or a change request)."}
    me = _login()
    author = (pr.get("user") or {}).get("login")
    if event != "COMMENT" and me and author == me:
        return {**base, "blocked": "GitHub doesn't let you approve or request changes on your own pull request. "
                                   "You can leave a review comment instead."}
    head = pr.get("head", {}).get("sha", "")
    files = _get(f"/repos/{repo}/pulls/{n}/files?per_page=100", f"read the files of PR #{n}", "pr")
    p["commit_id"] = head            # the review is pinned to the commit that was shown
    summary = [["Pull request", f"#{n} {pr.get('title', '')} ({pr.get('head', {}).get('ref')} → {pr.get('base', {}).get('ref')})"],
               ["Review", {"APPROVE": "Approve", "REQUEST_CHANGES": "Request changes", "COMMENT": "Comment"}[event]],
               ["Repository", repo], ["On commit", head[:12]], ["Files changed", str(len(files))]]
    diff = "\n".join([f"+ review: {event}"] + [f"+ {line}" for line in (text or "(no text)").splitlines()[:40]]
                     + ["", f"Files in this pull request (as of {head[:12]}):"]
                     + [f"  {f['filename']} ({f['status']} +{f['additions']}/-{f['deletions']})" for f in files[:60]])
    return {**base, "summary": summary, "diff": diff, "head_sha": head}


def review_commit(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    repo, n = repo_of(p), int(p["number"])
    body = {"event": str(p["event"]).upper(), "commit_id": p.get("commit_id") or None}
    if str(p.get("body") or "").strip():
        body["body"] = str(p["body"]).strip()
    res = _send("POST", f"/repos/{repo}/pulls/{n}/reviews", {k: v for k, v in body.items() if v}, (200,),
                f"submit the review on PR #{n} in {repo}", "pr", (ctx.principal.audit_id, "review_pr", f"github:{repo}#{n}"))
    return {"done": "reviewed", "repo": repo, "number": n, "state": res.get("state"), "review_url": res.get("html_url")}


def _notify(repo: str, issue: dict[str, Any], action: str) -> None:
    try:
        from backend.core.store import emit

        emit("github", f"GitHub issue #{issue.get('number')} {action} in {repo}: {issue.get('title', '')}", url=issue.get("html_url"))
    except Exception:
        pass
