"""Live tool status for the Tools space: real availability, granted scopes and recent executions.

Nothing here is a static "Active" flag. Microsoft availability comes from the `scp` claim of the live token,
GitHub from the configured token's actual permission on the repository, and WayPoint from whether its
membership API answers. Activity comes from the hash-chained audit ledger: only this principal's entries.
"""

from __future__ import annotations

from typing import Any

from backend.aios import gate, identity, m365_tools
from backend.aios.agent import FRIENDLY
from backend.aios.identity import IdentityDenied, Tier
from backend.core.store import get_db


LABELS = {
    "calendar.meetings": "Meetings and attendees", "calendar.bookings": "Who booked time with you",
    "teams.mentions": "Teams @mentions", "teams.messages": "Teams messages", "teams.directory": "Your teams and channels",
    "teams.activity": "Teams activity", "access.scopes": "Microsoft permissions check",
    "sharepoint.brief": "Document briefs (SharePoint, OneDrive)", "index.answer": "Answers from released documents",
    "github.list_prs": "GitHub pull requests", "github.list_issues": "GitHub issues", "github.pr_inspect": "PR review with spec check",
    "github.diagnose": "Bug diagnosis", "waypoint.requirement": "WayPoint requirements", "ontology.impact": "Impact across linked work",
    "github.draft_fix_pr": "Draft fix PRs", "waypoint.draft_cr": "Draft change requests", "teams.prepare_card": "Draft Teams updates",
    "github.merge_pr": "Merge a pull request", "sharepoint.publish_revision": "Publish a document revision",
    "waypoint.approve_cr": "Approve a change request", "teams.post_channel_update": "Post a Teams channel update",
}


def _summary(detail: str) -> str:
    """'meetings=2; window=last 30 day(s) | args:... | 412ms' -> '2 meetings · last 30 day(s)'."""
    head = detail.split(" | ")[0]
    parts = []
    for bit in head.split("; "):
        k, _, v = bit.partition("=")
        if k in ("meetings", "mentions", "messages", "teams", "items", "bookings"):
            parts.append(f"{v} {k if v != '1' else k.rstrip('s')}")
        elif k == "window":
            from backend.aios.agent import Composer

            parts.append(Composer.span(v))
        elif k == "missing" and not v.isdigit():
            parts.append(f"needs {v}")
    return " · ".join(parts) if parts else ("" if "=" in head else head[:120])


def _github() -> dict[str, Any]:
    try:
        from backend.connectors import github_actions

        perm = github_actions.repo_permission()
        return {"state": "ready" if perm else "blocked", "detail": "" if perm else "the GitHub token can't reach the repository"}
    except Exception as e:
        return {"state": "blocked", "detail": f"{type(e).__name__}: {str(e)[:120]}"}


def _waypoint() -> dict[str, Any]:
    try:
        from backend.aios import acl

        ok = acl.waypoint_membership().get("ok")
        return {"state": "ready" if ok else "blocked",
                "detail": "" if ok else "WayPoint hasn't shared project membership with Cosmo yet (its admin can enable this)"}
    except Exception as e:
        return {"state": "blocked", "detail": f"{type(e).__name__}: {str(e)[:120]}"}


def activity(audit_id: str, limit: int = 40) -> list[dict[str, Any]]:
    with get_db() as c:
        rows = c.execute("""select created_at, action, resource, decision, detail, entry_hash from audit_ledger
                            where actor_id = ? and (action like 'tool:%' or action like 'stage:%' or action like 'inspect:%'
                                  or action like 'commit:%' or action like 'reject:%' or action like 'gate:%')
                            order by seq desc limit ?""", (audit_id, limit)).fetchall()
    out = []
    for r in rows:
        kind, _, tool = r["action"].partition(":")
        out.append({"at": r["created_at"], "kind": "run" if kind == "tool" else kind, "tool": tool, "decision": r["decision"],
                    "label": LABELS.get(tool, FRIENDLY.get(tool, tool)), "summary": _summary(r["detail"]) if kind == "tool" else "",
                    "detail": r["detail"][:300], "hash": r["entry_hash"][:16]})
    return out


def live(actor_id: str) -> dict[str, Any]:
    try:
        principal = identity.resolve_principal(actor_id)
    except IdentityDenied as e:
        return {"identity": {"error": str(e)}, "scopes": None, "connectors": {}, "tools": [], "activity": []}
    from backend.connectors import ms_oauth

    try:
        tok = ms_oauth.token_scopes(actor_id)
        scopes, scope_source = tok["scopes"], tok["source"]
    except Exception:
        scopes, scope_source = None, "not signed in"
    gh, wp = _github(), _waypoint()
    connectors = {
        "microsoft": {"state": "ready" if scopes else "blocked", "detail": "" if scopes else "Sign in with Microsoft"},
        "github": gh, "waypoint": wp,
        "index": {"state": "ready", "detail": ""},
    }
    source_state = {"github": gh, "waypoint": wp, "index": connectors["index"], "ontology": connectors["index"]}
    tools = []
    for t in gate.REGISTRY.values():
        if t.name.startswith("test."):
            continue
        if t.name in m365_tools.TOOL_CAPS or t.source in ("teams", "calendar", "sharepoint", "microsoft"):
            a = m365_tools.tool_availability(scopes, t.name) if t.name in m365_tools.TOOL_CAPS else \
                {"state": "ready" if scopes else "not_signed_in", "missing": []}
        else:
            src = source_state.get(t.source, {"state": "source_enforced"})
            a = {"state": src["state"], "missing": [], "detail": src.get("detail", "")}
        if t.tier not in principal.tiers:
            a = {**a, "state": "blocked", "detail": "not enabled for your account by your Microsoft admin"}
        tools.append({"name": t.name, "label": LABELS.get(t.name, t.description), "tier": t.tier.value, "source": t.source,
                      "description": t.description, **a})
    return {"identity": principal.describe(), "scopes": scopes, "scope_source": scope_source, "connectors": connectors,
            "tools": tools, "activity": activity(principal.audit_id), "write_gate": Tier.WRITE.value}
