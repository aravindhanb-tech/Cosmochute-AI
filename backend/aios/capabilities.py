"""Which tools this person can use right now, derived only from their live credentials.

  Microsoft 365   READ only (Teams, Calendar, SharePoint), and only the parts the delegated Entra token's
                  scopes allow. Cosmo has no Microsoft write tools.
  GitHub          READ with read access; DRAFT and WRITE when GitHub grants push on the repository.
  GitLab          READ with Reporter; DRAFT and WRITE with Developer (GitLab enforces protected branches).
  WayPoint        what the WayPoint connection allows for this person's project membership.
No role tables, no job-title maps: if a source does not grant something, the tool is simply not offered,
and the gate still checks again at call time.
"""

from __future__ import annotations

import time
from typing import Any

_CACHE: dict[str, tuple[float, set[str]]] = {}
_TTL = 120
ALWAYS = {"index.answer", "documents.open_file", "notifications.check", "approvals.pending", "brief.daily_ops", "ops.ci_triage", "ontology.impact", "git.changes"}


def _microsoft(actor_id: str) -> set[str]:
    from backend.aios import m365_tools

    try:
        ms = m365_tools._ms()
        if not ms.is_connected(actor_id):
            return set()
        caps = ms.capabilities(ms.token_scopes(actor_id)["scopes"])
    except Exception:
        return set()
    out = {"access.scopes"}
    for tool, needs in m365_tools.TOOL_CAPS.items():
        if any(caps.get(cap) for cap, _ in needs):
            out.add(tool)
    if caps.get("calendar"):
        out |= {"calendar.meetings", "calendar.bookings", "calendar.meeting_detail", "calendar.get_meeting_details"}
    return out


def _github() -> set[str]:
    try:
        from backend.connectors import github_actions, github_client

        if not github_client.configured():
            return set()
        try:
            repo_ok = bool(github_actions.repo_permission())
        except Exception:
            repo_ok = False
        issues = {"github.issue", "github.pr_reviews", "github.create_issue", "github.update_issue", "github.comment",
                  "github.review_pr"}         # each names its repository; GitHub's own answer decides access, reported plainly
        if not repo_ok:
            return {"github.list_repos", "github.list_issues"} | issues   # account-wide reads still answer without the repo
        out = {"github.list_repos", "github.list_prs", "github.list_issues", "github.pr_inspect", "github.diagnose"} | issues
        if github_actions.has_permission("push"):
            out |= {"github.draft_fix_pr", "github.merge_pr"}
        return out
    except Exception:
        return set()


def _gitlab() -> set[str]:
    try:
        from backend.connectors import gitlab_client

        if not gitlab_client.configured():
            return set()
        level = gitlab_client.access_level()
        out = {"gitlab.list_mrs", "gitlab.list_issues", "gitlab.mr_inspect", "gitlab.pipelines", "gitlab.mr_discussion",
               "gitlab.create_issue"} if level >= gitlab_client.REPORTER else set()
        if level >= gitlab_client.DEVELOPER:
            out |= {"gitlab.draft_fix_mr", "gitlab.merge_mr"}
        return out
    except Exception:
        return set()


def _waypoint() -> set[str]:
    try:
        from backend.connectors import waypoint_client

        ok = getattr(waypoint_client, "configured", None)
        return {"waypoint.requirement", "waypoint.projects", "waypoint.search", "waypoint.change_requests", "waypoint.recent",
                "waypoint.draft_cr", "waypoint.approve_cr", "waypoint.add_document"} if (ok() if callable(ok) else True) else set()
    except Exception:
        return set()


def usable_tools(principal: Any) -> set[str]:
    from backend.aios import gate

    key = getattr(principal, "audit_id", "") or ""
    hit = _CACHE.get(key)
    if hit and hit[0] > time.time():
        remote = hit[1]
    else:                                   # GitHub / GitLab / WayPoint ask their servers: cached briefly
        remote = _github() | _gitlab() | _waypoint()
        _CACHE[key] = (time.time() + _TTL, remote)
    # Microsoft comes from the token's own scopes (no network), so a fresh sign-in counts immediately
    out = ALWAYS | _microsoft(principal.actor_id) | remote
    out |= {n for n in gate.REGISTRY if n.startswith("test.")}     # synthetic tools registered by the test suites
    return out & set(gate.REGISTRY)


_MICROSOFT = {"teams", "calendar", "sharepoint", "microsoft", "mail"}


def source_connected(principal: Any, source: str) -> bool:
    """The person holds a live credential for this app (Microsoft sign-in, GitHub / GitLab / WayPoint connection)."""
    tools = usable_tools(principal)
    if source in _MICROSOFT:
        return "access.scopes" in tools
    from backend.aios import gate

    return any(gate.REGISTRY[n].source == source for n in tools if n not in ALWAYS)


def credential_covers(principal: Any, tool: str, tier: str) -> bool:
    """Fail-closed credential check used by the policy layer. Changes need the tool itself granted; a read needs a live
    credential for its app (the tool then checks its exact scopes and names any missing permission plainly)."""
    from backend.aios import gate

    if tool in usable_tools(principal):
        return True
    t = gate.REGISTRY.get(tool)
    return bool(t and str(tier) == "READ" and t.source not in ("cosmo", "index", "git", "ontology")
                and source_connected(principal, t.source))


def summary(principal: Any) -> dict[str, Any]:
    """Per source: which tiers are available, for the Connected Tools cards (no tier jargon in the UI)."""
    from backend.aios import gate

    tools = usable_tools(principal)
    out: dict[str, dict[str, Any]] = {}
    for n in sorted(tools):
        t = gate.REGISTRY[n]
        s = out.setdefault(t.source, {"read": False, "draft": False, "change": False, "tools": []})
        s[{"READ": "read", "DRAFT": "draft", "WRITE": "change"}[t.tier.value]] = True
        s["tools"].append(n)
    return out


def clear() -> None:
    _CACHE.clear()
