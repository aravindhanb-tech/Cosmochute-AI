"""READ / DRAFT / WRITE MCP gate. Write safety lives here, in code, not in prompts.

Every tool is classified below. `invoke()` runs, in order:
  1. tool lookup (unknown -> deny)
  2. identity from the signed-in Entra credentials (fail-closed); tiers capped only by Entra app roles
     on the token, if any. Each source tool still enforces its own permission under that account.
  3. provenance: DRAFT and WRITE need `user_intent` (parsed from the person's own message).
     Text read from tools or proposed by a model can never trigger them.
  4. READ  -> handler runs, audited
     DRAFT -> sandbox validator must pass, handler runs inside the sandbox, audited
     WRITE -> never runs here. It is staged as an approval with a diff hash and an idempotency key.
  5. `inspect()` (step 1) returns the full diff and its hash and marks the approval inspected.
     `approve_and_commit()` (step 2) needs the same human, the inspected hash, the idempotency key,
     an unexpired approval, and a fresh preview whose hash still matches; then commits exactly once.

Approve/commit is exposed only on the authenticated HTTP API (a human click), never as an MCP tool
and never from chat text.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from backend.aios import git_tools as G, identity, m365_tools as M, untrusted, waypoint_tools as WP, workflows
from backend.aios import doc_files as DF, m365_people as MP, waypoint_docs as WD
from backend.aios import sharepoint_ask as SPA
from backend.aios import github_write as GW
from backend.aios import ops_tools as OPS, spec_watch as SW
from backend.aios import teams_send as TS
from backend.aios.db import LOCK, conn
from backend.aios.identity import IdentityDenied, Principal, Tier
from backend.aios.workflows import Ctx, Skipped
from backend.core.store import append_audit, emit, now


class GateDenied(PermissionError):
    pass


Handler = Callable[[Ctx, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    tier: Tier
    source: str
    description: str
    handler: Handler | None = None                       # READ / DRAFT
    sandbox: Callable[[dict[str, Any]], str | None] | None = None   # DRAFT
    preview: Handler | None = None                       # WRITE
    commit: Handler | None = None                        # WRITE
    schema: dict[str, Any] = field(default_factory=dict)


def _workflow(name: str, ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios.codemode import workflows

    return workflows.run(name, ctx.actor_id, ctx.principal, args)


def _daily_ops(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios.codemode import workflows

    return workflows.run("daily_ops_digest", ctx.actor_id, ctx.principal, args)


def _obj(props: dict[str, str], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": {k: {"type": v} for k, v in props.items()}, "required": required or []}


W = workflows
REGISTRY: dict[str, Tool] = {t.name: t for t in [
    # ---------------- READ
    Tool("calendar.meetings", Tier.READ, "calendar",
         "Your past and/or upcoming meetings (any date range): subject, times, Teams or not, organizer, every attendee "
         "with their response, join link.", M.calendar_meetings,
         schema=_obj({"when": "string", "start": "string", "end": "string", "days_back": "integer", "days_ahead": "integer",
                      "query": "string", "person": "string", "booked_by_others": "boolean", "attendance": "boolean"})),
    Tool("calendar.meeting_detail", Tier.READ, "calendar",
         "One meeting in full: attendees and responses, agenda from the invite, attached and linked files, and its Teams "
         "meeting chat. Use the meeting's event_id or ref from an earlier answer, or its subject; next=true for the "
         "meeting in progress or the next one to start.", M.calendar_meeting_detail,
         schema=_obj({"event_id": "string", "ref": "string", "query": "string", "start": "string", "next": "boolean"})),
    Tool("calendar.get_meeting_details", Tier.READ, "calendar",
         "The complete record of one meeting by its event_id from an earlier answer: subject, date and time, status, "
         "recurrence, organizer, every attendee with RSVP, join link or location, and the invite's agenda as plain text.",
         M.calendar_get_meeting_details, schema=_obj({"event_id": "string"}, ["event_id"])),
    Tool("teams.mentions", Tier.READ, "teams",
         "Who @mentioned you (matched on your Entra id) in Teams chats, meeting chats and channels: sender, where, when, snippet.",
         M.teams_mentions, schema=_obj({"days": "integer", "start": "string", "end": "string", "person": "string", "channel": "string"})),
    Tool("teams.messages", Tier.READ, "teams",
         "Recent Teams messages, optionally only from one teammate (by name) or one chat/channel (by name).",
         M.teams_messages, schema=_obj({"days": "integer", "start": "string", "end": "string", "person": "string",
                                         "channel": "string", "chat": "string"})),
    Tool("teams.directory", Tier.READ, "teams", "Teams you belong to and their channels.", M.teams_directory,
         schema=_obj({})),
    Tool("teams.chats", Tier.READ, "teams",
         "Your Teams chats and group chats: name, type, every member, member count and the latest post; filter by name or "
         "kind=group; posts=true adds the recent posts of the matching chat(s), including yours; awaiting=true keeps chats "
         "where someone else posted last within `days` (who may be waiting on a reply).", MP.teams_chats,
         schema=_obj({"name": "string", "kind": "string", "posts": "boolean", "days": "integer", "limit": "integer",
                     "awaiting": "boolean"})),
    Tool("teams.members", Tier.READ, "teams",
         "Exact member list and member count of a chat, a team or a channel, by name.", MP.teams_members,
         schema=_obj({"name": "string", "chat": "string", "team": "string", "channel": "string"})),
    Tool("people.find", Tier.READ, "microsoft",
         "Find a colleague by name or email (company directory when permitted, else people you share chats and meetings with).",
         MP.people_find, schema=_obj({"name": "string"}, ["name"])),
    Tool("calendar.free_busy", Tier.READ, "calendar",
         "When named people (and you) are busy, and the open slots you share, for a day or the next days.",
         MP.calendar_free_busy, schema=_obj({"people": "array", "day": "string", "start": "string", "end": "string",
                                             "days_ahead": "integer", "duration": "integer", "tz_offset_min": "integer",
                                             "part": "string"})),
    Tool("access.scopes", Tier.READ, "microsoft",
         "Microsoft Graph permissions on your live token and which tools they unlock or block.", M.access_scopes, schema=_obj({})),
    Tool("teams.activity", Tier.READ, "teams", "Who messaged or @mentioned you in Teams (chats and channels).",
         W.teams_activity, schema=_obj({"days": "integer"})),
    Tool("calendar.bookings", Tier.READ, "calendar", "Meetings other people booked on your calendar.",
         W.calendar_bookings, schema=_obj({"days": "integer"})),
    Tool("sharepoint.ask", Tier.READ, "sharepoint",
         "Answer a question about documents in SharePoint / OneDrive (PDF, Word, Excel): searches your sites and OneDrive live, "
         "reads the best matching file now and quotes the passages that answer it, with citations. list=true lists matching files.",
         SPA.sharepoint_ask, schema=_obj({"question": "string", "cite": "string", "list": "boolean", "focus": "string"})),
    Tool("sharepoint.brief", Tier.READ, "sharepoint", "Short brief of a SharePoint document with revision and section citations.",
         W.sharepoint_brief, schema=_obj({"cite": "string", "url": "string", "query": "string", "focus": "string"})),
    Tool("documents.open_file", Tier.READ, "index",
         "Find a file by its name (e.g. report.pdf) in SharePoint/OneDrive, WayPoint and Cosmo's document library, and give a "
         "short cited overview; with cite + focus, read a section or answer a question about the open file.", DF.open_file,
         schema=_obj({"filename": "string", "cite": "string", "focus": "string"})),
    Tool("index.answer", Tier.READ, "index", "Answer only from released, permitted, indexed sources (refuses otherwise).",
         W.released_answer, schema=_obj({"question": "string"}, ["question"])),
    Tool("github.list_repos", Tier.READ, "github",
         "Repositories the connected GitHub token can access (count, names, visibility, last push); optional name/owner/visibility filter.",
         W.github_list_repos, schema=_obj({"name": "string", "owner": "string", "visibility": "string", "limit": "integer"})),
    Tool("github.list_prs", Tier.READ, "github", "Open pull requests with linked requirement ids.",
         W.github_list_prs, schema=_obj({"state": "string"})),
    Tool("github.list_issues", Tier.READ, "github",
         "Open issues of the repository, or with recent/mine/days: issues raised or updated lately across your GitHub "
         "account's repositories (read live), with linked requirement ids.",
         W.github_list_issues, schema=_obj({"state": "string", "days": "integer", "mine": "boolean", "recent": "boolean"})),
    Tool("notifications.check", Tier.READ, "cosmo",
         "Your live notifications from every connected app (meetings starting, Teams mentions, released documents, GitHub "
         "issues / PRs / CI, GitLab, WayPoint), read now, with each app's connection state.",
         W.notifications_check, schema=_obj({"source": "string", "kind": "string"})),
    Tool("brief.daily_ops", Tier.READ, "cosmo",
         "Today's brief in one step: today's meetings with attendees, RSVPs, join links and agendas; the exact number of "
         "pending approvals; open GitLab merge requests whose pipeline failed and the WayPoint items they block. Each "
         "app is read with your own sign-in and skipped when it isn't connected.",
         lambda ctx, a: _daily_ops(ctx, a), schema=_obj({"date": "string", "tz_offset_min": "integer"})),
    Tool("approvals.pending", Tier.READ, "cosmo",
         "Changes you asked for that are waiting for your review (Inspect Diff, then Approve & Commit): what, which app, "
         "when it expires. Read from Cosmo's own approval queue.",
         lambda ctx, a: pending_approvals(ctx, a), schema=_obj({})),
    Tool("github.issue", Tier.READ, "github", "One GitHub issue with its description, state, labels and latest comments.",
         GW.issue_read, schema=_obj({"number": "integer", "repo": "string"}, ["number"])),
    Tool("github.pr_reviews", Tier.READ, "github", "Reviews on a GitHub pull request and who is still asked to review it.",
         GW.pr_reviews, schema=_obj({"number": "integer", "repo": "string"}, ["number"])),
    Tool("github.pr_inspect", Tier.READ, "github", "PR diff, checks and WayPoint/spec cross-check.",
         W.github_pr_inspect, schema=_obj({"number": "integer"}, ["number"])),
    Tool("github.diagnose", Tier.READ, "github", "Diagnose an issue, a PR's failing checks or a failed run.",
         W.github_diagnose, schema=_obj({"number": "integer", "run_id": "integer", "kind": "string"})),
    Tool("gitlab.list_mrs", Tier.READ, "gitlab", "Open GitLab merge requests with pipeline status and linked requirement ids.",
         G.gitlab_list_mrs, schema=_obj({"state": "string"})),
    Tool("gitlab.list_issues", Tier.READ, "gitlab", "Open GitLab issues, or one issue by number.",
         G.gitlab_list_issues, schema=_obj({"state": "string", "number": "integer"})),
    Tool("gitlab.mr_inspect", Tier.READ, "gitlab", "A GitLab merge request's diff, pipelines and WayPoint/spec cross-check.",
         G.gitlab_mr_inspect, schema=_obj({"number": "integer"}, ["number"])),
    Tool("gitlab.pipelines", Tier.READ, "gitlab", "Recent GitLab CI/CD pipelines, or one pipeline's jobs and failing logs.",
         G.gitlab_pipelines, schema=_obj({"ref": "string", "pipeline_id": "integer"})),
    Tool("git.changes", Tier.READ, "git", "Open pull requests and merge requests across GitHub and GitLab.",
         G.git_changes, schema=_obj({})),
    Tool("waypoint.requirement", Tier.READ, "waypoint", "A WayPoint requirement with its digital-thread impact.",
         W.waypoint_requirement, schema=_obj({"req_id": "string"}, ["req_id"])),
    Tool("waypoint.projects", Tier.READ, "waypoint", "The WayPoint projects you are a member of, with requirement and verification counts.",
         WP.waypoint_projects, schema=_obj({})),
    Tool("waypoint.search", Tier.READ, "waypoint",
         "Search requirements in your WayPoint projects by words or ID (title, shall statement, rationale); "
         "optional project name, verification status filter, or unverified=true for requirements not yet verified.",
         WP.waypoint_search, schema=_obj({"query": "string", "project": "string", "verification_status": "string",
                                          "unverified": "boolean", "recent": "boolean"})),
    Tool("ontology.impact", Tier.READ, "ontology", "Objects linked to an ontology object (impact analysis).",
         W.ontology_impact, schema=_obj({"obj_id": "string", "depth": "integer"}, ["obj_id"])),
    # ---------------- DRAFT (sandboxed)
    Tool("github.draft_fix_pr", Tier.DRAFT, "github", "Create a cosmo-fix/* branch and a DRAFT pull request.",
         W.github_draft_fix_pr, sandbox=W.sandbox_fix_pr,
         schema=_obj({"ref_number": "integer", "base": "string", "branch": "string", "title": "string", "body": "string",
                      "edits": "array"}, ["edits"])),
    Tool("gitlab.draft_fix_mr", Tier.DRAFT, "gitlab", "Create a cosmo-fix/* branch, commit the fix and open a Draft merge request.",
         G.gitlab_draft_fix_mr, sandbox=G.sandbox_fix_mr,
         schema=_obj({"ref_number": "integer", "base": "string", "branch": "string", "title": "string", "body": "string",
                      "edits": "array"}, ["edits"])),
    Tool("waypoint.draft_cr", Tier.DRAFT, "waypoint", "Draft a WayPoint change request inside Cosmo (not sent).",
         W.waypoint_draft_cr, sandbox=W.sandbox_local,
         schema=_obj({"req_id": "string", "title": "string", "reason": "string", "proposed": "string"}, ["req_id"])),
    # ---------------- WRITE (two-step human approval)
    Tool("github.create_issue", Tier.WRITE, "github",
         "Open a new GitHub issue (title, optional body, labels, assignees; repo as owner/name, default repository otherwise). "
         "Staged for your review; nothing is created until you approve.",
         preview=GW.create_issue_preview, commit=GW.create_issue_commit,
         schema=_obj({"title": "string", "body": "string", "labels": "array", "assignees": "array", "repo": "string"}, ["title"])),
    Tool("github.update_issue", Tier.WRITE, "github",
         "Edit, close (completed / not planned) or reopen a GitHub issue, change labels or assignees, optionally with a comment. "
         "Staged for your review.", preview=GW.update_issue_preview, commit=GW.update_issue_commit,
         schema=_obj({"number": "integer", "repo": "string", "title": "string", "body": "string", "state": "string",
                      "state_reason": "string", "add_labels": "array", "remove_labels": "array", "assignees": "array",
                      "comment": "string"}, ["number"])),
    Tool("github.comment", Tier.WRITE, "github", "Add a comment to a GitHub issue or pull request. Staged for your review.",
         preview=GW.comment_preview, commit=GW.comment_commit,
         schema=_obj({"number": "integer", "body": "string", "repo": "string"}, ["number", "body"])),
    Tool("github.review_pr", Tier.WRITE, "github",
         "Submit a pull-request review: COMMENT, APPROVE or REQUEST_CHANGES, with text. Pinned to the commit you reviewed; "
         "staged for your review.", preview=GW.review_preview, commit=GW.review_commit,
         schema=_obj({"number": "integer", "event": "string", "body": "string", "repo": "string"}, ["number", "event"])),
    Tool("github.merge_pr", Tier.WRITE, "github", "Merge a pull request into its base branch.",
         preview=W.write_github_merge_preview, commit=W.write_github_merge_commit,
         schema=_obj({"number": "integer", "method": "string"}, ["number"])),
    Tool("gitlab.merge_mr", Tier.WRITE, "gitlab", "Merge a GitLab merge request into its target branch.",
         preview=G.write_gitlab_merge_preview, commit=G.write_gitlab_merge_commit,
         schema=_obj({"number": "integer", "method": "string"}, ["number"])),
    Tool("gitlab.mr_discussion", Tier.WRITE, "gitlab",
         "Start a discussion on a GitLab merge request (e.g. a specification it implements changed). Staged for your review.",
         preview=OPS.mr_discussion_preview, commit=OPS.mr_discussion_commit,
         schema=_obj({"number": "integer", "body": "string", "mr_title": "string", "reason": "string"}, ["number", "body"])),
    Tool("gitlab.create_issue", Tier.WRITE, "gitlab",
         "Create a GitLab issue (e.g. from a Teams thread), linked to the WayPoint items it names. Staged for your review.",
         preview=OPS.create_issue_preview, commit=OPS.create_issue_commit,
         schema=_obj({"title": "string", "description": "string", "labels": "array", "waypoint_ids": "array", "people": "array"},
                     ["title"])),
    Tool("sharepoint.spec_changes", Tier.READ, "sharepoint",
         "What changed in a SharePoint / OneDrive specification since Cosmo last read it: requirement statements added, "
         "removed or changed, with page or section.", SW.spec_changes, schema=_obj({"cite": "string"}, ["cite"])),
    Tool("ops.ci_triage", Tier.READ, "cosmo",
         "Why a GitLab pipeline failed (the newest failed one when none is named): failed jobs and log lines, the merge "
         "request, the WayPoint items it holds up, its author and a free slot you share today.",
         lambda ctx, a: _workflow("gitlab_mr_ci_triage", ctx, {k: v for k, v in a.items() if k != "stage_invite"}),
         schema=_obj({"pipeline_id": "integer", "ref": "string", "mr": "integer", "tz_offset_min": "integer"})),
    Tool("calendar.book_meeting", Tier.WRITE, "calendar",
         "Book a meeting on your Outlook calendar and invite people (optionally as a Teams meeting). Staged for your review; "
         "nothing is sent until you approve.", preview=MP.book_preview, commit=MP.book_commit,
         schema=_obj({"in_minutes": "integer", "subject": "string", "attendees": "array", "day": "string", "time": "string", "start": "string",
                      "duration": "integer", "online": "boolean", "body": "string", "tz_offset_min": "integer",
                      "notify_chat": "boolean", "notify_text": "string"}, ["attendees"])),
    Tool("teams.send_message", Tier.WRITE, "teams",
         "Send a Teams message to people by name (1:1 chat), optionally with SharePoint / OneDrive files attached and read "
         "access given to them. Staged for your review; nothing is sent until you approve.",
         preview=TS.preview, commit=TS.commit,
         schema=_obj({"to": "array", "text": "string", "files": "array", "uploads": "array"}, ["to"])),
    Tool("sharepoint.upload_share", Tier.WRITE, "sharepoint",
         "Upload files you attached in chat to your OneDrive (Cosmo uploads folder) and give the people you name access, "
         "optionally with a Teams message to them. Staged for your review; nothing is uploaded until you approve.",
         preview=TS.upload_preview, commit=TS.upload_commit,
         schema=_obj({"uploads": "array", "share_with": "array", "text": "string", "folder": "string"}, ["uploads"])),
    Tool("waypoint.change_requests", Tier.READ, "waypoint",
         "Change requests (deviations / waivers) in your WayPoint projects, newest first; optional project.",
         WP.waypoint_change_requests, schema=_obj({"project": "string", "limit": "integer"})),
    Tool("waypoint.recent", Tier.READ, "waypoint",
         "What changed lately in WayPoint: recently updated requirements and the newest change requests.",
         WP.waypoint_recent, schema=_obj({"project": "string", "limit": "integer"})),
    Tool("waypoint.add_document", Tier.WRITE, "waypoint",
         "Add PDF / Word / Excel files the user attached in chat to a WayPoint project (stored in WayPoint only).",
         preview=WD.preview, commit=WD.commit,
         schema=_obj({"files": "array", "project": "string"}, ["files"])),
    Tool("waypoint.approve_cr", Tier.WRITE, "waypoint", "Approve a WayPoint change request.",
         preview=W.write_waypoint_approve_preview, commit=W.write_waypoint_approve_commit,
         schema=_obj({"cr_id": "string", "comment": "string"}, ["cr_id"])),
]}


def _ttl() -> int:
    try:
        return max(60, min(int(os.environ.get("COSMO_APPROVAL_TTL_SECONDS", "900")), 86400))
    except ValueError:
        return 900


def _canon(v: Any) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"), default=str)


def _sha(v: Any) -> str:
    return hashlib.sha256(_canon(v).encode()).hexdigest()


def classify(name: str) -> Tier:
    t = REGISTRY.get(name)
    if not t:
        raise GateDenied(f"Unknown tool {name}")
    return t.tier


def _deny(who: str, name: str, why: str) -> GateDenied:
    append_audit(who, "aios", f"gate:{name}", name, "DENY", why[:200])
    return GateDenied(why)


class NotConnected(GateDenied):
    """The person's own delegated credential doesn't cover this tool's app (a read is skipped, not an error)."""


_TIER_MSG = {"READ": "Your Microsoft account isn't set up to read company data through Cosmo.",
             "DRAFT": "Your Microsoft account isn't set up to prepare drafts through Cosmo.",
             "WRITE": "Your Microsoft account isn't set up to make changes through Cosmo."}


def _check(actor_id: str, name: str, provenance: str, principal: Principal | None, agent: str = "cosmo") -> tuple[Tool, Principal]:
    """Who may call what is decided by policy (Cedar + relationship check, backend/aios/policy), fail-closed; this
    function only turns a deny into plain words for the person."""
    from backend.aios import policy

    tool = REGISTRY.get(name)
    if not tool:
        raise _deny(actor_id, name, f"Unknown tool {name}")
    try:
        principal = principal or identity.resolve_principal(actor_id)
    except IdentityDenied as e:
        raise _deny(actor_id, name, str(e))
    who = principal.audit_id
    d = policy.authorize(principal, name, tier=tool.tier.value, actor_id=actor_id, provenance=provenance, agent=agent)
    if d.allowed:
        return tool, principal
    ids = set(d.policy_ids)
    if ids & {"cosmo.forbid.missing-credential", "cosmo.forbid.no-relationship"} and not ids & {"cosmo.forbid.cross-user"}:
        from backend.aios.codemode.mcp_credential_proxy import _missing

        raise NotConnected(_missing(name))
    msg = policy.deny_message(d)
    if not msg and tool.tier not in principal.tiers:
        msg = _TIER_MSG[tool.tier.value] + " Your Microsoft admin manages this."
    if not msg and tool.tier != Tier.READ and provenance != untrusted.USER_INTENT:
        msg = "I only prepare or change things when you ask for it directly in your own message."
    raise _deny(who, name, msg or "I couldn't confirm you're allowed to do that, so I stopped.")


def invoke(actor_id: str, name: str, args: dict[str, Any] | None = None, provenance: str = untrusted.MODEL,
           principal: Principal | None = None) -> dict[str, Any]:
    """Single entry point for chat, MCP and HTTP. Default provenance is the least trusted one."""
    from backend.aios import observability as obs

    tool = REGISTRY.get(name)
    with obs.span(f"tool.{name}", obs.TOOL, tool__name=name, tool__tier=tool.tier.value if tool else "unknown",
                  **{k.replace(".", "__"): v for k, v in obs.args_digest(args).items()}) as sp:
        out = _invoke(actor_id, name, args, provenance, principal)
        sp.set_attribute("tool.status", str((out or {}).get("status", "")))
        return out


def _permission_note(actor_id: str, name: str) -> str:
    """For Microsoft tools, name the exact delegated permission that is missing (plain words, no admin jargon)."""
    try:
        from backend.aios import m365_tools

        if name not in m365_tools.TOOL_CAPS:
            return ""
        ms = m365_tools._ms()
        scopes = ms.token_scopes(actor_id)["scopes"] if ms.is_connected(actor_id) else None
        miss = m365_tools.tool_availability(scopes, name).get("missing") or []
        perms = sorted({m["permission"] for m in miss})
        return f"Your Microsoft sign-in doesn't include {', '.join(perms)}, so I can't do that yet." if perms else ""
    except Exception:
        return ""


def _invoke(actor_id: str, name: str, args: dict[str, Any] | None = None, provenance: str = untrusted.MODEL,
            principal: Principal | None = None) -> dict[str, Any]:
    args = dict(args or {})
    try:
        tool, principal = _check(actor_id, name, provenance, principal)
    except NotConnected as e:
        t = REGISTRY.get(name)
        if t is None:
            raise
        msg = _permission_note(actor_id, name) or str(e)
        if t.tier == Tier.READ:
            return {"tool": name, "tier": "READ", "principal": getattr(principal, "label", ""), "status": "skipped", "skipped": msg,
                    "not_connected": True}
        return {"tool": name, "tier": t.tier.value, "principal": getattr(principal, "label", ""), "status": "denied", "denied": msg,
                "skipped": msg, "not_connected": True}
    ctx = Ctx(actor_id, principal, provenance)
    who = principal.audit_id
    base = {"tool": name, "tier": tool.tier.value, "principal": principal.label}
    t0 = time.perf_counter()
    if tool.tier == Tier.READ:
        try:
            out = tool.handler(ctx, args)
        except Skipped as e:
            _exec_audit(who, name, "SKIP", str(e), args, t0)
            return {**base, "status": "skipped", "skipped": str(e)}
        except Exception as e:
            _exec_audit(who, name, "ERROR", f"{type(e).__name__}: {e}", args, t0)
            raise
        _exec_audit(who, name, "PARTIAL" if (out or {}).get("missing") else "ALLOW", summarize(out), args, t0)
        return {**base, "status": "ok", "result": out}
    if tool.tier == Tier.DRAFT:
        why = tool.sandbox(args) if tool.sandbox else "No sandbox defined"
        if why:
            raise _deny(who, name, f"I can only prepare this as a safe draft, and {why[:1].lower() + why[1:]}")
        out = tool.handler(ctx, args)
        _exec_audit(who, name, "BLOCKED" if out.get("blocked") else "ALLOW", summarize(out), args, t0)
        append_audit(who, "aios", f"draft:{name}", out.get("draft_id", name), "ALLOW" if not out.get("blocked") else "BLOCKED",
                     str(out.get("note") or out.get("blocked") or "")[:200])
        return {**base, "status": "blocked" if out.get("blocked") else "drafted", "result": out}
    return stage(ctx, tool, args)


# ---------------------------------------------------------------- execution log (hash-chained)

def summarize(out: Any) -> str:
    """One line on what a tool returned: list sizes and missing permissions, never content."""
    if not isinstance(out, dict):
        return "returned"
    parts = [f"{k}={len(v)}" for k, v in out.items() if isinstance(v, list) and k not in ("granted_scopes", "errors", "missing")][:6]
    if out.get("missing"):
        parts.append("missing=" + ",".join(sorted({m["permission"] for m in out["missing"]}))[:120])
    if out.get("window"):
        parts.append(f"window={out['window']}")
    return "; ".join(parts) or "returned"


def _exec_audit(who: str, name: str, decision: str, detail: str, args: dict[str, Any], t0: float) -> None:
    keys = ",".join(sorted(args)) or "-"
    append_audit(who, "aios", f"tool:{name}", name, decision,
                 f"{detail[:300]} | args:{keys} | {round((time.perf_counter() - t0) * 1000)}ms")


# ---------------------------------------------------------------- WRITE: stage -> inspect -> approve & commit

def _row(approval_id: str):
    with conn() as c:
        r = c.execute("select * from aios_approvals where approval_id = ?", (approval_id,)).fetchone()
    if not r:
        raise GateDenied("Unknown approval.")
    return r


def _public(r, with_diff: bool = False) -> dict[str, Any]:
    prev = json.loads(r["preview_json"])
    out = {"approval_id": r["approval_id"], "tool": r["tool"], "tier": "WRITE", "status": r["status"],
           "idem_key": r["idem_key"], "title": prev.get("title"), "target": prev.get("target"),
           "summary": prev.get("summary", []), "warnings": prev.get("warnings", []), "blocked": prev.get("blocked"),
           "expires_in": max(0, int(r["expires_at"] - time.time())), "created_at": r["created_at"],
           "editable": {k: v for k, v in json.loads(r["params_json"]).items() if k in EDITABLE and isinstance(v, str)}
           if r["status"] in ("staged", "inspected") else {}}
    if with_diff:
        out.update(diff=prev.get("diff") or prev.get("body_preview") or "", diff_hash=r["diff_hash"],
                   cross_check=prev.get("cross_check"), impact=prev.get("impact"))
    if r["result_json"]:
        out["result"] = json.loads(r["result_json"])
    return out


def stage(ctx: Ctx, tool: Tool, args: dict[str, Any]) -> dict[str, Any]:
    params = dict(args)
    preview = tool.preview(ctx, params)   # may normalise params (e.g. pins the PR head SHA)
    idem = _sha([tool.name, ctx.actor_id, params])
    with LOCK, conn() as c:
        prior = c.execute("select * from aios_approvals where idem_key = ?", (idem,)).fetchone()
        if prior and prior["status"] in ("staged", "inspected") and prior["expires_at"] > time.time():
            return {"tool": tool.name, "tier": "WRITE", "principal": ctx.principal.label, "status": "approval_required",
                    "deduplicated": True, "approval": _public(prior)}
        if prior and prior["status"] == "committed":
            return {"tool": tool.name, "tier": "WRITE", "principal": ctx.principal.label, "status": "already_committed",
                    "approval": _public(prior)}
        if prior:
            c.execute("delete from aios_approvals where idem_key = ?", (idem,))
        aid = f"APR-{uuid.uuid4().hex[:10].upper()}"
        c.execute("""insert into aios_approvals (approval_id, tool, actor_id, principal_oid, params_json, preview_json, diff_hash,
                     idem_key, status, created_at, expires_at) values (?,?,?,?,?,?,?,?,?,?,?)""",
                  (aid, tool.name, ctx.actor_id, ctx.principal.oid, _canon(params), json.dumps(preview, default=str),
                   _sha([params, preview.get("diff"), preview.get("summary")]), idem,
                   "blocked" if preview.get("blocked") else "staged", now(), time.time() + _ttl()))
        c.commit()
    append_audit(ctx.principal.audit_id, "aios", f"stage:{tool.name}", aid, "BLOCKED" if preview.get("blocked") else "PENDING",
                 str(preview.get("title") or tool.name)[:180])
    return {"tool": tool.name, "tier": "WRITE", "principal": ctx.principal.label,
            "status": "blocked" if preview.get("blocked") else "approval_required", "approval": _public(_row(aid))}


def _owned(actor_id: str, r) -> Principal:
    if r["actor_id"] != actor_id:
        raise _deny(actor_id, r["tool"], "This approval belongs to another session.")
    if r["expires_at"] < time.time():
        with LOCK, conn() as c:
            c.execute("update aios_approvals set status = 'expired' where approval_id = ?", (r["approval_id"],))
            c.commit()
        raise _deny(actor_id, r["tool"], "This approval expired. Ask me again to prepare it.")
    _tool, principal = _check(actor_id, r["tool"], untrusted.USER_INTENT, None)  # re-read credentials now
    if principal.oid != r["principal_oid"]:
        raise _deny(principal.audit_id, r["tool"], "Only the person who requested this change can approve it.")
    return principal


def inspect(actor_id: str, approval_id: str) -> dict[str, Any]:
    """Step 1: show the exact diff and its hash; marks the approval inspected."""
    r = _row(approval_id)
    principal = _owned(actor_id, r)
    if r["status"] not in ("staged", "inspected"):
        raise GateDenied(f"This request is already {r['status']}.")
    with LOCK, conn() as c:
        c.execute("update aios_approvals set status = 'inspected', inspected_at = ?, inspected_hash = ? where approval_id = ?",
                  (now(), r["diff_hash"], approval_id))
        c.commit()
    append_audit(principal.audit_id, "aios", f"inspect:{r['tool']}", approval_id, "ALLOW", f"diff {r['diff_hash'][:16]} inspected")
    return _public(_row(approval_id), with_diff=True)


def approve_and_commit(actor_id: str, approval_id: str, idem_key: str, diff_hash: str) -> dict[str, Any]:
    """Step 2: commit exactly once, only after inspection of this exact diff by this human."""
    from backend.core import policy_gate
    from backend.core.store import claim_event_idempotency, record_event_idempotency_result

    r = _row(approval_id)
    principal = _owned(actor_id, r)
    policy_gate.enforce_human_approver(actor_id, r["tool"], [])
    if r["status"] == "committed":
        return {**_public(r), "deduplicated": True}
    if r["status"] != "inspected" or not r["inspected_at"]:
        raise _deny(principal.audit_id, r["tool"], "Review the changes first, then approve.")
    if idem_key != r["idem_key"] or diff_hash != r["inspected_hash"]:
        raise _deny(principal.audit_id, r["tool"], "This approval doesn't match the changes you reviewed. Review them again.")
    tool = REGISTRY[r["tool"]]
    ctx = Ctx(actor_id, principal, untrusted.USER_INTENT)
    params = json.loads(r["params_json"])
    fresh = tool.preview(ctx, dict(params))
    if fresh.get("blocked"):
        raise _deny(principal.audit_id, r["tool"], f"This can't go ahead right now: {fresh['blocked']}")
    if _sha([params, fresh.get("diff"), fresh.get("summary")]) != r["diff_hash"]:
        with LOCK, conn() as c:
            c.execute("update aios_approvals set status = 'rejected' where approval_id = ?", (approval_id,))
            c.commit()
        raise _deny(principal.audit_id, r["tool"], "The target changed after you reviewed it. Ask me again so you can review the latest version.")
    is_new, prior = claim_event_idempotency(f"aios:{r['idem_key']}", "aios_gate", r["tool"])
    if not is_new:
        return {**_public(r), "deduplicated": True, "result": prior}
    try:
        result = tool.commit(ctx, params)
    except Exception as e:
        with LOCK, conn() as c:
            c.execute("update aios_approvals set status = 'failed', result_json = ? where approval_id = ?",
                      (json.dumps({"error": f"{type(e).__name__}: {str(e)[:300]}"}), approval_id))
            c.commit()
        append_audit(principal.audit_id, "aios", f"commit:{r['tool']}", approval_id, "ERROR", f"{type(e).__name__}: {str(e)[:150]}")
        raise
    record_event_idempotency_result(f"aios:{r['idem_key']}", result)
    with LOCK, conn() as c:
        c.execute("update aios_approvals set status = 'committed', approved_at = ?, result_json = ? where approval_id = ?",
                  (now(), json.dumps(result, default=str), approval_id))
        c.commit()
    append_audit(principal.audit_id, "aios", f"commit:{r['tool']}", approval_id, "ALLOW",
                 f"approved after inspection; diff {r['diff_hash'][:16]}; idem {r['idem_key'][:16]}")
    emit("aios", f"{r['tool']} committed after two-step approval", approval_id=approval_id)
    try:
        from backend.aios.improvement import trajectory_exporter

        trajectory_exporter.record_approved_change(principal, _row(approval_id))
    except Exception:
        import logging

        logging.getLogger("cosmo.improvement").exception("could not record the approved change")
    return {**_public(_row(approval_id)), "result": result}


# changes a fixed, event-driven workflow may stage (never commit) for the person it runs for (Cedar: workflow-staged)
WORKFLOW_STAGEABLE = frozenset({"calendar.book_meeting", "gitlab.mr_discussion", "gitlab.create_issue"})
EDITABLE = ("title", "body", "comment", "message", "text", "description", "subject", "content", "summary", "note")


def revise(actor_id: str, approval_id: str, edits: dict[str, Any]) -> dict[str, Any]:
    """The person edits the wording of a staged change before approving it. Only text fields can change; the change is
    previewed again and must be inspected again (a new diff and hash), so approval always matches what was reviewed."""
    r = _row(approval_id)
    principal = _owned(actor_id, r)
    if r["status"] not in ("staged", "inspected"):
        raise _deny(principal.audit_id, r["tool"], f"This request is already {r['status']}.")
    params = json.loads(r["params_json"])
    edits = {k: v for k, v in (edits or {}).items() if k in EDITABLE and k in params and isinstance(v, str)}
    if not edits:
        raise _deny(principal.audit_id, r["tool"], "Only the wording (such as the title or text) can be edited here.")
    if any(len(v) > 60_000 for v in edits.values()):
        raise _deny(principal.audit_id, r["tool"], "That text is too long.")
    before = {k: params[k] for k in edits}
    new = {**params, **edits}
    if new == params:
        return _public(r, with_diff=True)
    tool = REGISTRY[r["tool"]]
    ctx = Ctx(actor_id, principal, untrusted.USER_INTENT)
    preview = tool.preview(ctx, dict(new))
    with LOCK, conn() as c:
        c.execute("update aios_approvals set params_json = ?, preview_json = ?, diff_hash = ?, idem_key = ?, status = ?, "
                  "inspected_at = null, inspected_hash = null where approval_id = ?",
                  (_canon(new), json.dumps(preview, default=str), _sha([new, preview.get("diff"), preview.get("summary")]),
                   _sha([tool.name, actor_id, new]), "blocked" if preview.get("blocked") else "staged", approval_id))
        c.commit()
    append_audit(principal.audit_id, "aios", f"revise:{r['tool']}", approval_id, "ALLOW", "edited before approval: " + ", ".join(sorted(edits)))
    try:
        from backend.aios.improvement import fast_loop

        fast_loop.capture("diff_edit", principal, {"tool": r["tool"], "approval_id": approval_id, "before": before,
                                                   "after": {k: new[k] for k in edits}})
    except Exception:
        import logging

        logging.getLogger("cosmo.improvement").exception("could not record the edit")
    return _public(_row(approval_id), with_diff=True)


def reject(actor_id: str, approval_id: str) -> dict[str, Any]:
    r = _row(approval_id)
    if r["actor_id"] != actor_id:
        raise GateDenied("This approval belongs to another session.")
    with LOCK, conn() as c:
        c.execute("update aios_approvals set status = 'rejected' where approval_id = ? and status in ('staged','inspected','blocked')",
                  (approval_id,))
        c.commit()
    append_audit(f"entra:{r['principal_oid']}", "aios", f"reject:{r['tool']}", approval_id, "ALLOW", "rejected by user")
    return _public(_row(approval_id))


def pending(actor_id: str) -> list[dict[str, Any]]:
    with conn() as c:
        rows = c.execute("""select * from aios_approvals where actor_id = ? and status in ('staged','inspected')
                            and expires_at > ? order by created_at desc""", (actor_id, time.time())).fetchall()
    return [_public(r) for r in rows]


def pending_approvals(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """READ tool: this person's staged changes still awaiting review, each paused at its review thread's interrupt()."""
    from backend.aios.kernel import review

    items = []
    for a in pending(ctx.actor_id):
        try:
            paused = review.waiting(a["approval_id"]) is not None
        except Exception:
            paused = False
        items.append({"approval_id": a["approval_id"], "tool": a.get("tool", ""), "title": a.get("title") or a.get("tool", ""),
                      "target": a.get("target") or "", "source": (REGISTRY[a["tool"]].source if a.get("tool") in REGISTRY else ""),
                      "status": a.get("status", ""), "inspected": a.get("status") == "inspected",
                      "created_at": a.get("created_at"), "expires_in": a.get("expires_in"), "paused_for_review": paused})
    return {"pending": items, "total": len(items)}


def catalog(actor_id: str) -> dict[str, Any]:
    try:
        principal: Principal | None = identity.resolve_principal(actor_id)
        desc: dict[str, Any] = principal.describe()
    except IdentityDenied as e:
        principal, desc = None, {"error": str(e)}
    tools = [{"name": t.name, "tier": t.tier.value, "source": t.source, "description": t.description,
              "allowed": bool(principal and t.tier in principal.tiers),
              "enforced_by": "source tool permission" + (" + two-step approval" if t.tier == Tier.WRITE else "")}
             for t in REGISTRY.values()]
    return {"identity": desc, "tools": tools}


def mcp_tools() -> list[dict[str, Any]]:
    """MCP tools/list. WRITE tools only *stage*; approve/commit is never an MCP tool."""
    return [{"name": t.name, "description": f"[{t.tier.value}] {t.description}"
             + (" Stages a two-step human approval; does not execute." if t.tier == Tier.WRITE else ""),
             "inputSchema": t.schema or {"type": "object", "properties": {}}} for t in REGISTRY.values()]
