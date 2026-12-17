"""Unified Git layer: GitLab tools next to the GitHub ones, with the same normalized shapes and the same
ontology object types (a merge request is a PullRequest object; GitLab issues are Issue objects).

READ    gitlab.list_mrs, gitlab.list_issues, gitlab.mr_inspect, gitlab.pipelines, git.changes (both providers)
DRAFT   gitlab.draft_fix_mr: cosmo-fix/* branch + commit + Draft merge request (never the target branch)
WRITE   gitlab.merge_mr: preview + commit, only via Inspect Diff -> Approve and Commit
Every call runs with the configured GitLab token; GitLab's own access level decides what is allowed.
"""

from __future__ import annotations

import uuid
from typing import Any

from backend.aios import ontology, untrusted
from backend.aios.workflows import Ctx, Skipped
from backend.core.store import append_audit


def _gl():
    from backend.connectors import gitlab_client

    if not gitlab_client.configured():
        raise Skipped("GitLab isn't connected. Set GITLAB_TOKEN and GITLAB_PROJECT to use merge requests and pipelines.")
    return gitlab_client


def gitlab_acl() -> list[str]:
    from backend.connectors import gitlab_client

    return [f"gitlab:{gitlab_client.project()}"] if gitlab_client.project() else []


def reconcile_mr(mr: dict[str, Any]) -> dict[str, Any]:
    oid = f"pr:gitlab:{mr['number']}"
    res = ontology.record(ontology.Obj(oid, "PullRequest", "gitlab", f"!{mr['number']}", mr.get("title", ""), mr.get("state", ""),
                                       (mr.get("head_sha") or "")[:12], "general", mr.get("html_url") or "",
                                       {"head_ref": mr.get("head_ref"), "base_ref": mr.get("base_ref"), "draft": mr.get("draft")},
                                       gitlab_acl()), content=[mr.get("title"), mr.get("state"), mr.get("head_sha")])
    ids = ontology._link_mentions(oid, f"{mr.get('title', '')}\n{mr.get('body', '')}\n{mr.get('head_ref', '')}", "implements", "gitlab")
    return {**res, "ids": ids}


def reconcile_gl_issue(it: dict[str, Any]) -> dict[str, Any]:
    oid = f"issue:gitlab:{it['number']}"
    res = ontology.record(ontology.Obj(oid, "Issue", "gitlab", f"#{it['number']}", it.get("title", ""), it.get("state", ""),
                                       (it.get("updated_at") or "")[:19], "general", it.get("html_url") or "", None, gitlab_acl()),
                          content=[it.get("title"), it.get("state"), it.get("body")])
    return {**res, "ids": ontology._link_mentions(oid, f"{it.get('title', '')}\n{it.get('body', '')}", "references", "gitlab")}


# ---------------------------------------------------------------- READ

def gitlab_list_mrs(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    gl = _gl()
    res = gl.list_merge_requests(str(args.get("state") or "opened"), 30)
    for mr in res["items"]:
        r = reconcile_mr(mr)
        mr["linked_ids"] = r["ids"]["requirements"] + r["ids"]["change_requests"]
        mr.pop("body", None)
    append_audit(ctx.principal.audit_id, "aios", "read:gitlab_mrs", f"gitlab:{gl.project()}", "ALLOW", f"{len(res['items'])} MR(s)")
    return res


def gitlab_list_issues(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    gl = _gl()
    if args.get("number"):
        it = gl.issue(int(args["number"]))
        body = untrusted.scan(it.pop("body", ""), f"gitlab:issue#{it['number']}")
        reconcile_gl_issue({**it, "body": body.text})
        return {"items": [{**it, "body": body.text[:2000], "flags": body.flags}]}
    res = gl.list_issues(str(args.get("state") or "opened"), 30)
    for it in res["items"]:
        r = reconcile_gl_issue(it)
        it["linked_ids"] = r["ids"]["requirements"] + r["ids"]["change_requests"]
        it["flags"] = untrusted.scan(it.get("body", ""), "gitlab:issue").flags
        it.pop("body", None)
    append_audit(ctx.principal.audit_id, "aios", "read:gitlab_issues", f"gitlab:{gl.project()}", "ALLOW", f"{len(res['items'])} issue(s)")
    return res


def gitlab_mr_inspect(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import workflows

    gl = _gl()
    n = int(args["number"])
    d = gl.mr_detail(n)
    mr = d["mr"]
    body = untrusted.scan(mr.pop("body", ""), f"gitlab:mr!{n}")
    rec = reconcile_mr({**mr, "body": body.text})
    xc = workflows._cross_check(ctx, f"{mr['title']}\n{body.text}\n{mr['head_ref']}\n" + "\n".join(f["patch"] for f in d["files"]))
    append_audit(ctx.principal.audit_id, "aios", "read:gitlab_mr_diff", f"gitlab:mr!{n}", "ALLOW",
                 f"{len(d['files'])} file(s); head {(mr['head_sha'] or '')[:12]}")
    return {"mr": mr, "files": d["files"], "pipelines": d["pipelines"], "body": body.text[:3000], "body_flags": body.flags,
            "cross_check": xc, "impact": rec.get("impact", [])}


def gitlab_pipelines(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    gl = _gl()
    if args.get("pipeline_id"):
        d = gl.pipeline_detail(int(args["pipeline_id"]))
        for j in d["failed"]:
            j["log_tail"] = [untrusted.scan(ln, "gitlab:job").text[:300] for ln in j.get("log_tail", [])]
        return {"items": [d["pipeline"]], "detail": d}
    res = gl.list_pipelines(20, args.get("ref") or None)
    append_audit(ctx.principal.audit_id, "aios", "read:gitlab_pipelines", f"gitlab:{gl.project()}", "ALLOW", f"{len(res['items'])} pipeline(s)")
    return res


def git_changes(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Open pull requests and merge requests across every connected Git provider, newest first."""
    from backend.connectors import github_client, gitlab_client

    items: list[dict[str, Any]] = []
    errors: list[str] = []
    if github_client.configured():
        r = github_client.list_pulls("open", 30)
        items += [{**p, "provider": "github"} for p in r.get("items", [])]
        if r.get("error"):
            errors.append(f"GitHub: {r['error']}")
    if gitlab_client.configured():
        r = gitlab_client.envelope(gitlab_client.list_merge_requests, "opened", 30)
        items += r.get("items", [])
        if r.get("error"):
            errors.append(f"GitLab: {r['error']}")
    for it in items:
        it.pop("body", None)
    items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    return {"items": items[:40], "errors": errors}


# ---------------------------------------------------------------- DRAFT

def sandbox_fix_mr(args: dict[str, Any]) -> str | None:
    from backend.connectors import gitlab_client

    if not str(args.get("branch") or gitlab_client.FIX_PREFIX).startswith(gitlab_client.FIX_PREFIX):
        return f"Draft fixes must use a {gitlab_client.FIX_PREFIX}* branch."
    if not args.get("edits"):
        return "No file changes to stage."
    for e in args["edits"]:
        p = str(e.get("path") or "")
        if not p or p.startswith(("/", "\\")) or ".." in p.split("/") or len(str(e.get("content") or "")) > 200_000:
            return f"Unsafe or oversized file change: {p or '(no path)'}"
    return None


def gitlab_draft_fix_mr(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import workflows

    gl = _gl()
    ref = args.get("ref_number")
    branch = str(args.get("branch") or f"{gl.FIX_PREFIX}{ref or uuid.uuid4().hex[:6]}")
    if not branch.startswith(gl.FIX_PREFIX):
        branch = gl.FIX_PREFIX + branch
    edits = [{"path": str(e["path"]), "content": str(e["content"])} for e in args["edits"]]
    title = str(args.get("title") or (f"Fix #{ref}" if ref else "Cosmo fix"))
    xc = workflows._cross_check(ctx, f"{title}\n{args.get('body') or ''}\n" + "\n".join(e["content"][:20000] for e in edits))
    body = [str(args.get("body") or ""), "", "---", "**Cosmo digital-thread check** (generated; draft for human review)"]
    if ref:
        body.append(f"Closes #{int(ref)}")
    body += [f"- {r['req_id']} ({'found in WayPoint' if r['found'] else 'NOT found in WayPoint'}): {r['shall'][:200]}"
             for r in xc["requirements"]] or ["- No requirement id referenced. Add one if this change affects a baselined requirement."]
    res = gl.draft_fix_mr(args.get("base"), branch, title, "\n".join(body), edits)
    reconcile_mr({"number": res["number"], "title": title, "state": "open", "body": "\n".join(body), "head_ref": branch,
                  "base_ref": res["base"], "html_url": res.get("url"), "draft": True})
    did = workflows._save_draft(ctx, "gitlab.draft_fix_mr", f"branch:{branch}", {"branch": branch, "title": title}, res)
    return {"draft_id": did, "mr": res, "cross_check": xc,
            "note": f"Draft MR !{res['number']} opened from {branch}. Merging needs Inspect Diff → Approve and Commit."}


# ---------------------------------------------------------------- WRITE (run only by the approval flow)

def write_gitlab_merge_preview(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    gl = _gl()
    d = gitlab_mr_inspect(ctx, {"number": p["number"]})
    mr = d["mr"]
    if mr["state"] != "open":
        return {"blocked": f"Merge request !{mr['number']} is {mr['state']}."}
    if mr["draft"]:
        return {"blocked": f"Merge request !{mr['number']} is still a draft. Mark it ready in GitLab first."}
    if not gl.has_access(gl.DEVELOPER):
        return {"blocked": "Your GitLab access to this project can't merge (needs Developer or Maintainer)."}
    p["sha"] = mr["head_sha"]
    failing = [x for x in d["pipelines"][:1] if x.get("status") not in ("success", "skipped", "manual", None)]
    return {"title": f"Merge GitLab MR !{mr['number']}: {mr['title']}", "target": f"{mr['head_ref']} → {mr['base_ref']}",
            "summary": [f"Head {mr['head_sha'][:12]}", f"Latest pipeline: {d['pipelines'][0]['status'] if d['pipelines'] else 'none'}"]
            + ([f"Pipeline is {failing[0]['status']}: merging anyway needs your explicit approval."] if failing else []),
            "diff": "\n".join(f"--- {f['filename']} ({f['status']} +{f['additions']}/-{f['deletions']})\n{f['patch']}" for f in d["files"])[:60000],
            "cross_check": {"requirements": d["cross_check"]["requirements"], "denied": d["cross_check"]["denied"]}}


def write_gitlab_merge_commit(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    gl = _gl()
    res = gl.merge_mr(int(p["number"]), str(p.get("sha") or ""), squash=str(p.get("method") or "squash") == "squash")
    oid = f"decision:gitlab:merge-{p['number']}"
    ontology.record(ontology.Obj(oid, "Decision", "gitlab", f"merge !{p['number']}", f"Merged MR !{p['number']}", "approved",
                                 str(res.get("sha") or "")[:12]))
    ontology.link(oid, f"pr:gitlab:{p['number']}", "decides", source="gitlab")
    return res
