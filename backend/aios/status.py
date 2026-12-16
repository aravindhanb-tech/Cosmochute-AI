"""Live tool status for the Tools space: real availability, granted scopes and recent executions.

Nothing here is a static "Active" flag. Microsoft availability comes from the `scp` claim of the live token,
GitHub from the configured token's actual permission on the repository, and WayPoint from whether its
membership API answers. Activity comes from the hash-chained audit ledger: only this principal's entries.
"""

from __future__ import annotations

from typing import Any

from backend.aios import gate, identity, m365_tools
from backend.aios.identity import IdentityDenied, Tier
from backend.core.store import get_db


def _github() -> dict[str, Any]:
    try:
        from backend.connectors import github_actions

        perm = github_actions.repo_permission()
        return {"state": "ready" if perm else "blocked", "detail": f"repository permission: {perm or 'none'}"}
    except Exception as e:
        return {"state": "blocked", "detail": f"{type(e).__name__}: {str(e)[:120]}"}


def _waypoint() -> dict[str, Any]:
    try:
        from backend.aios import acl

        ok = acl.waypoint_membership().get("ok")
        return {"state": "ready" if ok else "blocked",
                "detail": "project membership readable" if ok else "membership API not readable: WayPoint items stay hidden (fail-closed)"}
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
        "microsoft": {"state": "ready" if scopes else "blocked", "detail": scope_source},
        "github": gh, "waypoint": wp,
        "index": {"state": "ready", "detail": "local governed index (source-mirrored ACLs)"},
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
            a = {**a, "state": "blocked", "detail": f"your Entra app roles don't include {t.tier.value}"}
        tools.append({"name": t.name, "tier": t.tier.value, "source": t.source, "description": t.description, **a,
                      "gate": {"READ": "runs automatically", "DRAFT": "sandboxed draft, on your request only",
                               "WRITE": "Inspect diff → Approve & commit"}[t.tier.value]})
    return {"identity": principal.describe(), "scopes": scopes, "scope_source": scope_source, "connectors": connectors,
            "tools": tools, "activity": activity(principal.audit_id), "write_gate": Tier.WRITE.value}
