"""In-tool actions: the person does the work inside Cosmo, the assistant helps, nothing runs on its own.

Every action is two steps:
  1. preview(actor, name, params) - validates input, checks the permission the connected tool grants,
     reads live state and returns exactly what will happen (diff, target, warnings) plus a signed,
     short-lived, single-use confirm token bound to this actor and these exact parameters.
  2. execute(actor, token) - verifies the token, re-checks the tool permission, runs the action once
     (idempotent on the token nonce) and writes the outcome to the SHA-256 audit ledger.

Cosmo adds no roles of its own. Permission comes from the tool:
  GitHub     - the token's repository permission (read / triage / write), and GitHub's own rules
               (branch protection, "authors can't approve their own PR", ...)
  Microsoft  - the signed-in account's delegated permissions plus SharePoint/Teams access lists
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable

from backend.core import auth
from backend.core.store import append_audit, claim_event_idempotency, emit, user

TOKEN_TTL = 600


class ActionBlocked(PermissionError):
    """The action can't run for this person (role, missing Microsoft permission, ...)."""


@dataclass(frozen=True)
class Spec:
    tool: str
    needs: str  # GitHub repository permission ("pull", "triage", "push") or Microsoft scope note
    preview: Callable[[str, dict[str, Any]], dict[str, Any]]
    execute: Callable[[str, dict[str, Any]], dict[str, Any]]
    label: str


# ---------------------------------------------------------------- authorization (from the tools)

def _tool_block(name: str, spec: Spec) -> str | None:
    """Why the connected tool doesn't let this person do the action, or None."""
    if spec.tool == "github":
        from backend.connectors import github_actions as gha
        from backend.connectors import github_client as gh

        if not gh.configured():
            return "GitHub is not connected (GITHUB_TOKEN / GITHUB_REPO)."
        have = gha.repo_permission()
        if not gha.has_permission(spec.needs):
            return (f"Your GitHub access to this repository is '{gha.PERM_LABEL.get(have or '', 'none')}'; "
                    f"{spec.label.lower()} needs '{gha.PERM_LABEL[spec.needs]}'. Change it in GitHub.")
        return None
    return None  # Microsoft actions are checked in their preview (delegated permission), then by Graph itself


def _authorize(actor_id: str, name: str, spec: Spec, resource: str) -> None:
    from backend.core import policy_gate

    policy_gate.authorize(actor_id, f"action:{name}", resource)  # signed-in identity + audit
    if spec.tool == "github":
        reason = _tool_block(name, spec)
        if reason:
            append_audit(actor_id, spec.tool, f"action:{name}", resource, "DENY", reason[:200])
            raise ActionBlocked(reason)


def _resource(name: str, p: dict[str, Any]) -> str:
    for k in ("number", "run_id"):
        if p.get(k):
            return f"{name.split('.')[0]}:{k}={p[k]}"
    return f"{name.split('.')[0]}:{p.get('channel_id') or p.get('parent_id') or p.get('branch') or 'repository'}"


# ---------------------------------------------------------------- confirm tokens

def _sign(payload: dict[str, Any]) -> str:
    b64 = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).decode()
    return f"{b64}.{hmac.new(auth._secret(), b64.encode(), hashlib.sha256).hexdigest()}"


def _unsign(token: str) -> dict[str, Any]:
    try:
        b64, sig = str(token).split(".", 1)
        if not hmac.compare_digest(sig, hmac.new(auth._secret(), b64.encode(), hashlib.sha256).hexdigest()):
            raise ValueError
        return json.loads(base64.urlsafe_b64decode(b64.encode()).decode())
    except (ValueError, binascii.Error, json.JSONDecodeError):
        raise ActionBlocked("Invalid confirmation. Preview the action again.") from None


# ---------------------------------------------------------------- engine

def catalog(actor_id: str) -> dict[str, Any]:
    """What the connected tools let this person do, for the UI to enable or explain buttons."""
    user(actor_id)
    ms = _ms_caps(actor_id)
    out: dict[str, Any] = {}
    gh_reason_cache: dict[str, str | None] = {}
    for name, s in SPECS.items():
        if s.tool == "github":
            if s.needs not in gh_reason_cache:
                try:
                    gh_reason_cache[s.needs] = _tool_block(name, s)
                except Exception as e:  # GitHub unreachable: say so instead of guessing
                    gh_reason_cache[s.needs] = f"GitHub check failed: {str(e)[:120]}"
            reason = gh_reason_cache[s.needs]
        else:
            reason = MS_READ_ONLY if s.tool in MS_READ_ONLY_TOOLS else _ms_gate_reason(name, ms)
        out[name] = {"tool": s.tool, "label": s.label, "allowed": reason is None, "reason": reason}
    return {"actions": out}


def preview(actor_id: str, name: str, params: dict[str, Any]) -> dict[str, Any]:
    spec = SPECS.get(name)
    if not spec:
        raise ValueError(f"Unknown action {name}")
    if spec.tool in MS_READ_ONLY_TOOLS:
        return {"action": name, "tool": spec.tool, "blocked": MS_READ_ONLY, "confirm_token": None}
    params = dict(params or {})
    resource = _resource(name, params)
    _authorize(actor_id, name, spec, resource)
    shown = spec.preview(actor_id, params)  # may normalize params in place
    if shown.get("blocked"):
        return {"action": name, "tool": spec.tool, **shown, "confirm_token": None}
    digest = hashlib.sha256(json.dumps([name, params], sort_keys=True, default=str).encode()).hexdigest()
    token = _sign({"a": actor_id, "n": name, "p": params, "d": digest, "exp": int(time.time()) + TOKEN_TTL,
                   "j": secrets.token_hex(12)})
    append_audit(actor_id, spec.tool, f"preview:{name}", resource, "ALLOW", shown.get("title", name)[:180])
    return {"action": name, "tool": spec.tool, **shown, "confirm_token": token, "expires_in": TOKEN_TTL}


def execute(actor_id: str, token: str) -> dict[str, Any]:
    claims = _unsign(token)
    if claims.get("a") != actor_id:
        raise ActionBlocked("This confirmation belongs to a different session.")
    if claims.get("exp", 0) < time.time():
        raise ActionBlocked("The confirmation expired. Preview the action again.")
    name, params = claims["n"], claims["p"]
    spec = SPECS.get(name)
    if not spec:
        raise ActionBlocked("Unknown action")
    if spec.tool in MS_READ_ONLY_TOOLS:
        raise ActionBlocked(MS_READ_ONLY)
    resource = _resource(name, params)
    _authorize(actor_id, name, spec, resource)  # tool permission may have changed since the preview
    is_new, prior = claim_event_idempotency(f"action:{claims['j']}", spec.tool, name)
    if not is_new:
        return {"ok": True, "deduplicated": True, "action": name, "result": prior}
    try:
        result = spec.execute(actor_id, params)
    except Exception as e:
        append_audit(actor_id, spec.tool, f"action:{name}", resource, "ERROR", f"{type(e).__name__}: {str(e)[:200]}")
        raise
    from backend.core.store import record_event_idempotency_result

    record_event_idempotency_result(f"action:{claims['j']}", result)
    append_audit(actor_id, spec.tool, f"action:{name}", resource, "ALLOW",
                 f"{spec.label} confirmed; preview {claims['d'][:12]}")
    emit(spec.tool, f"{spec.label}: {result.get('summary') or resource}", url=result.get("url"))
    return {"ok": True, "deduplicated": False, "action": name, "result": result}


# ---------------------------------------------------------------- helpers

def _text(p: dict[str, Any], key: str, limit: int, required: bool = True) -> str:
    val = str(p.get(key) or "").strip()
    if required and not val:
        raise ValueError(f"{key.replace('_', ' ').capitalize()} is required")
    if len(val) > limit:
        raise ValueError(f"{key} is too long ({limit} characters max)")
    p[key] = val
    return val


def _int(p: dict[str, Any], key: str) -> int:
    try:
        p[key] = int(p.get(key))
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number") from None
    return p[key]


# ---------------------------------------------------------------- GitHub

def _gha():
    from backend.connectors import github_actions

    return github_actions


def _p_comment(actor, p):
    gha = _gha()
    n = _int(p, "number")
    body = _text(p, "body", gha.MAX_COMMENT)
    target = "PR" if p.get("is_pr") else "issue"
    return {"title": f"Comment on {target} #{n}", "target": f"#{n}",
            "summary": [["Where", f"{target} #{n} in {_repo()}"], ["Posted as", "the Cosmo GitHub token"]],
            "body_preview": body, "warnings": []}


def _x_comment(actor, p):
    r = _gha().comment(p["number"], p["body"])
    return {**r, "summary": f"commented on #{p['number']}"}


def _p_issue_create(actor, p):
    gha = _gha()
    title = _text(p, "title", 250)
    body = _text(p, "body", gha.MAX_COMMENT, required=False)
    labels = [str(x).strip()[:50] for x in (p.get("labels") or []) if str(x).strip()][:10]
    p["labels"] = labels
    return {"title": f"Create issue: {title}", "target": _repo(),
            "summary": [["Repository", _repo()], ["Labels", ", ".join(labels) or "none"]],
            "body_preview": body, "warnings": []}


def _x_issue_create(actor, p):
    r = _gha().create_issue(p["title"], p["body"], p["labels"])
    return {**r, "summary": f"opened issue #{r['number']}"}


def _p_issue_state(actor, p):
    from backend.connectors import github_client as gh

    n = _int(p, "number")
    state = str(p.get("state") or "").lower()
    if state not in ("open", "closed"):
        raise ValueError("state must be open or closed")
    reason = str(p.get("reason") or "completed")
    if reason not in ("completed", "not_planned"):
        raise ValueError("reason must be completed or not_planned")
    p.update(state=state, reason=reason)
    issue = gh._get(f"/repos/{{repo}}/issues/{n}", cache=False)
    verb = "Close" if state == "closed" else "Reopen"
    warn = [] if issue["state"] != state else [f"Issue #{n} is already {state}."]
    return {"title": f"{verb} issue #{n}: {issue['title'][:120]}", "target": f"#{n}",
            "summary": [["Now", issue["state"]], ["After", state + (f" ({reason.replace('_', ' ')})" if state == "closed" else "")]],
            "warnings": warn}


def _x_issue_state(actor, p):
    r = _gha().set_issue_state(p["number"], p["state"], p.get("reason"))
    return {**r, "summary": f"issue #{p['number']} {r['state']}"}


def _p_review(actor, p):
    gha = _gha()
    n = _int(p, "number")
    event = str(p.get("event") or "").upper()
    if event not in ("APPROVE", "REQUEST_CHANGES", "COMMENT"):
        raise ValueError("event must be APPROVE, REQUEST_CHANGES or COMMENT")
    body = _text(p, "body", gha.MAX_COMMENT, required=event != "APPROVE")
    d = gha.pr_detail(n)
    p.update(event=event, sha=d["head_sha"])
    warns = []
    if d["checks_summary"]["failing"]:
        warns.append(f"{d['checks_summary']['failing']} check(s) are failing on this PR.")
    if event == "APPROVE":
        warns.append("GitHub does not let a PR author approve their own PR.")
    return {"title": f"{event.replace('_', ' ').title()} PR #{n}: {d['title'][:120]}", "target": f"PR #{n}",
            "summary": [["Head commit", d["head_sha"][:12]], ["Branch", f"{d['head_ref']} → {d['base_ref']}"],
                        ["Files", str(len(d["files"]))]],
            "body_preview": body, "warnings": warns}


def _x_review(actor, p):
    r = _gha().pr_review(p["number"], p["event"], p.get("body", ""), p["sha"])
    return {**r, "summary": f"{p['event'].lower().replace('_', ' ')} on PR #{p['number']}"}


def _p_merge(actor, p):
    gha = _gha()
    n = _int(p, "number")
    method = str(p.get("method") or "squash").lower()
    if method not in ("merge", "squash", "rebase"):
        raise ValueError("method must be merge, squash or rebase")
    d = gha.pr_detail(n)
    p.update(method=method, sha=d["head_sha"])
    cs = d["checks_summary"]
    blocked = None
    if d["state"] != "open":
        blocked = f"PR #{n} is {d['state']}."
    elif d["draft"]:
        blocked = "Draft PRs can't be merged. Mark it ready for review first."
    elif cs["failing"]:
        blocked = f"{cs['failing']} check(s) are failing. Fix them (or re-run) before merging."
    elif cs["pending"]:
        blocked = f"{cs['pending']} check(s) are still running."
    elif d["mergeable"] is False:
        blocked = "GitHub reports merge conflicts. Resolve them first."
    return {"title": f"Merge PR #{n}: {d['title'][:120]}", "target": f"PR #{n}",
            "summary": [["Into", d["base_ref"]], ["From", d["head_ref"]], ["Method", method],
                        ["Pinned to commit", d["head_sha"][:12]],
                        ["Checks", f"{cs['total'] - cs['failing'] - cs['pending']}/{cs['total']} passing"]],
            "warnings": ["Merging changes the base branch for everyone."], "blocked": blocked}


def _x_merge(actor, p):
    r = _gha().pr_merge(p["number"], p["sha"], p["method"])
    return {**r, "summary": f"merged PR #{p['number']} ({p['method']})"}


def _p_rerun(actor, p):
    from backend.connectors import github_client as gh

    rid = _int(p, "run_id")
    p["failed_only"] = bool(p.get("failed_only", True))
    run = gh._run(gh._get(f"/repos/{{repo}}/actions/runs/{rid}", cache=False))
    blocked = "This run is still in progress." if run.get("status") != "completed" else None
    return {"title": f"Re-run {'failed jobs of ' if p['failed_only'] else ''}{run.get('name')} #{run.get('run_number')}",
            "target": f"run {rid}",
            "summary": [["Workflow", str(run.get("name"))], ["Branch", str(run.get("branch") or run.get("head_branch") or "")],
                        ["Last result", str(run.get("conclusion"))]],
            "warnings": [] if run.get("conclusion") != "success" else ["This run already passed."], "blocked": blocked}


def _x_rerun(actor, p):
    r = _gha().rerun(p["run_id"], p["failed_only"])
    return {**r, "summary": f"re-ran run {p['run_id']}"}


def _p_fix_pr(actor, p):
    gha = _gha()
    base = gha.safe_branch(p.get("base") or gha.default_branch())
    branch = gha.safe_branch(p.get("branch") or "")
    if not branch.startswith(gha.FIX_PREFIX):
        branch = gha.safe_branch(gha.FIX_PREFIX + branch)
    if branch == base:
        raise ValueError("The fix branch must differ from the base branch")
    title = _text(p, "title", 250)
    body = _text(p, "body", gha.MAX_COMMENT, required=False)
    edits = p.get("edits") or []
    if not isinstance(edits, list) or not edits:
        raise ValueError("Add at least one file change")
    if len(edits) > gha.MAX_FILES:
        raise ValueError(f"At most {gha.MAX_FILES} files per fix")
    clean, diffs = [], []
    for e in edits:
        path = gha.safe_path(e.get("path"))
        content = str(e.get("content") or "")
        if len(content.encode("utf-8")) > gha.MAX_FILE_BYTES:
            raise ValueError(f"{path} is too large (512 KB max)")
        cur = gha.file_at(path, base)
        if cur["exists"] and cur["content"] == content:
            continue
        clean.append({"path": path, "content": content})
        diffs.append(gha.unified_diff(path, cur["content"], content) if cur["exists"] else f"new file: {path}\n" + content[:4000])
    if not clean:
        raise ValueError("No changes compared with the base branch")
    exists = gha.branch_sha(branch) is not None
    p.update(base=base, branch=branch, title=title, body=body, edits=clean)
    return {"title": f"Open fix PR: {title}", "target": f"{branch} → {base}",
            "summary": [["New branch", branch], ["Base", base], ["Files", ", ".join(e["path"] for e in clean)]],
            "diff": "\n".join(diffs)[:60_000], "body_preview": body,
            "warnings": [f"Nothing is pushed to {base}; the change goes to a new branch and PR for review."],
            "blocked": f"Branch {branch} already exists. Pick another name." if exists else None}


def _x_fix_pr(actor, p):
    r = _gha().fix_pr(p["base"], p["branch"], p["title"], p["body"], p["edits"])
    return {**r, "summary": f"opened fix PR #{r['number']} from {r['branch']}"}


def _repo() -> str:
    from backend.core.config import get_config

    return get_config().github_repo or "(repository)"


# ---------------------------------------------------------------- Microsoft 365 (delegated, the person's own access)

MS_READ_ONLY_TOOLS = ("teams", "m365")
MS_READ_ONLY = "Microsoft 365 is read-only for Cosmo (Teams, Calendar and SharePoint are read with your own access)."
_MS_NEEDS = {"teams.post_message": "ChannelMessage.Send", "sharepoint.upload_file": "Files.ReadWrite.All"}
_MS_CAP = {"teams.post_message": "post_channel_message", "sharepoint.upload_file": "write_files"}


def _ms_caps(actor_id: str) -> dict[str, bool]:
    from backend.connectors import ms_oauth

    try:
        return ms_oauth.capabilities(ms_oauth.current_session(actor_id).get("scopes", []))
    except Exception:
        return {}


def _ms_allowed(name: str, caps: dict[str, bool]) -> bool:
    return name not in _MS_CAP or bool(caps.get(_MS_CAP[name]))


def _ms_gate_reason(name: str, caps: dict[str, bool]) -> str | None:
    if not caps:
        return "Sign in with Microsoft first."
    if not _ms_allowed(name, caps):
        return f"Needs Microsoft permission {_MS_NEEDS[name]} (an Entra admin grants consent)."
    return None


def _ms_gate(actor_id: str, name: str) -> str | None:
    caps = _ms_caps(actor_id)
    if not caps:
        return "Sign in with Microsoft first."
    if not _ms_allowed(name, caps):
        return (f"Your Microsoft sign-in doesn't include {_MS_NEEDS[name]}. An Entra admin must grant consent for it "
                "on the Cosmo app registration; then sign in again.")
    return None


def _p_teams_post(actor, p):
    from backend.connectors import ms_oauth

    team = ms_oauth.graph_id(p.get("team_id"), "team id")
    chan = ms_oauth.graph_id(p.get("channel_id"), "channel id")
    text = _text(p, "text", 4000)
    blocked = _ms_gate(actor, "teams.post_message")
    names = ["", ""]
    if not blocked:
        names = [ms_oauth.graph(actor, "GET", f"/teams/{team}?$select=displayName").get("displayName", ""),
                 ms_oauth.graph(actor, "GET", f"/teams/{team}/channels/{chan}?$select=displayName").get("displayName", "")]
    return {"title": f"Post to Teams: {names[0]} › {names[1]}".strip(" :›"), "target": names[1] or "channel",
            "summary": [["Team", names[0] or p["team_id"]], ["Channel", names[1] or p["channel_id"]],
                        ["Posted as", "you (your Microsoft account)"]],
            "body_preview": text, "warnings": ["Everyone in the channel will see this message."], "blocked": blocked}


def _x_teams_post(actor, p):
    from backend.connectors import ms_oauth

    team = ms_oauth.graph_id(p["team_id"], "team id")
    chan = ms_oauth.graph_id(p["channel_id"], "channel id")
    res = ms_oauth.graph(actor, "POST", f"/teams/{team}/channels/{chan}/messages",
                         body={"body": {"contentType": "text", "content": p["text"]}}, write=True)
    return {"id": res.get("id"), "url": res.get("webUrl"), "summary": "posted a Teams channel message"}


def _p_upload(actor, p):
    from backend.connectors import ms_oauth

    drive = ms_oauth.graph_id(p.get("drive_id"), "drive id")
    parent = ms_oauth.graph_id(p.get("parent_id") or "root", "folder id")
    name = _text(p, "filename", 200)
    if any(c in name for c in '\\/:*?"<>|#%') or name.startswith(".") or ".." in name:
        raise ValueError("File name has characters SharePoint doesn't allow")
    try:
        data = base64.b64decode(str(p.get("content_b64") or ""), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("File content is not valid") from None
    if not data:
        raise ValueError("The file is empty")
    if len(data) > 4 * 1024 * 1024:
        raise ValueError("Files up to 4 MB can be uploaded here")
    p["replace"] = bool(p.get("replace"))
    p["sha256"] = hashlib.sha256(data).hexdigest()
    blocked = _ms_gate(actor, "sharepoint.upload_file")
    existing = None
    folder = ""
    if not blocked:
        folder = ms_oauth.graph(actor, "GET", f"/drives/{drive}/items/{parent}?$select=name,webUrl").get("name", "")
        try:
            existing = ms_oauth.graph(actor, "GET", f"/drives/{drive}/items/{parent}:/{urllib.parse.quote(name)}?$select=name,size,lastModifiedDateTime")
        except ms_oauth.GraphError as e:
            if e.status != 404:
                raise
    warns = []
    if existing and not p["replace"]:
        blocked = blocked or f"A file named {name} already exists here. Tick 'replace' to overwrite it, or rename."
    elif existing:
        warns.append(f"This replaces the existing {name} (SharePoint keeps the old version in its history).")
    return {"title": f"Upload {name} to SharePoint", "target": folder or "folder",
            "summary": [["Folder", folder or p.get("parent_id") or "root"], ["File", name],
                        ["Size", f"{len(data) / 1024:.1f} KB"], ["SHA-256", p["sha256"][:16]],
                        ["Uploaded as", "you (your Microsoft account)"]],
            "warnings": warns, "blocked": blocked}


def _x_upload(actor, p):
    from backend.connectors import ms_oauth

    data = base64.b64decode(p["content_b64"])
    if hashlib.sha256(data).hexdigest() != p["sha256"]:
        raise ActionBlocked("File content changed after the preview.")
    drive = ms_oauth.graph_id(p["drive_id"], "drive id")
    parent = ms_oauth.graph_id(p.get("parent_id") or "root", "folder id")
    behavior = "replace" if p["replace"] else "fail"
    res = ms_oauth.graph(actor, "PUT",
                         f"/drives/{drive}/items/{parent}:/{urllib.parse.quote(p['filename'])}:/content"
                         f"?@microsoft.graph.conflictBehavior={behavior}",
                         raw=data, write=True)
    return {"id": res.get("id"), "url": res.get("webUrl"), "summary": f"uploaded {p['filename']} to SharePoint"}


SPECS: dict[str, Spec] = {
    "github.comment": Spec("github", "pull", _p_comment, _x_comment, "Comment"),
    "github.issue_create": Spec("github", "pull", _p_issue_create, _x_issue_create, "Create issue"),
    "github.issue_state": Spec("github", "triage", _p_issue_state, _x_issue_state, "Close or reopen issue"),
    "github.pr_review": Spec("github", "pull", _p_review, _x_review, "Review pull request"),
    "github.pr_merge": Spec("github", "push", _p_merge, _x_merge, "Merge pull request"),
    "github.rerun": Spec("github", "push", _p_rerun, _x_rerun, "Re-run workflow"),
    "github.fix_pr": Spec("github", "push", _p_fix_pr, _x_fix_pr, "Open fix pull request"),
    "teams.post_message": Spec("teams", "ChannelMessage.Send", _p_teams_post, _x_teams_post, "Post Teams message"),
    "sharepoint.upload_file": Spec("m365", "Files.ReadWrite.All", _p_upload, _x_upload, "Upload SharePoint file"),
}
