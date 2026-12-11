"""Fail-Closed Policy Gate: Entra ID SSO + WayPoint RBAC + Team Spaces ACL + Human Governance."""
import re
from dataclasses import dataclass
from typing import Iterable

from backend.core.store import append_audit, emit, user

VENDOR_PRICING_RE = re.compile(
    r"\b(vendor|pricing|price|quote|budget|cost|unit\s+cost|supplier|procurement|contract|rate|dollar|\$)\b",
    re.I,
)
EXEC_STRATEGY_RE = re.compile(r"\b(board|valuation|m&a|headcount|executive\s+comp)\b", re.I)
AI_APPROVAL_RE = re.compile(r"^(ai|agent|bot|lambda|step_functions)_", re.I)


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    actor_id: str
    role: str
    team_space: str
    groups: tuple[str, ...]
    reason: str
    fallback_owner: str | None = None


def resolve_identity(actor_id: str) -> PolicyDecision:
    """Resolve and validate Entra ID / WayPoint role identity; fails closed on unknown user."""
    try:
        u = user(actor_id)
    except KeyError:
        append_audit(actor_id or "anonymous", "unknown", "identity_check", "entra_id", "DENY", "Unknown identity; fail-closed")
        raise PermissionError(f"Fail-closed: unknown Entra ID / role '{actor_id}'")
    return PolicyDecision(
        allowed=True,
        actor_id=u["user_id"],
        role=u["role"],
        team_space=u.get("team_space", "default"),
        groups=tuple(u["groups"]),
        reason="Entra ID + WayPoint RBAC verified",
    )


def authorize(
    actor_id: str,
    action: str,
    resource: str,
    required_group: str | None = None,
) -> PolicyDecision:
    """Enforce fail-closed Team Space ACL and WayPoint permissions with immutable audit logging."""
    ident = resolve_identity(actor_id)
    if required_group and required_group not in ident.groups:
        fallback = "CEO / Leadership or Systems / AI Engineer"
        detail = f"Denied {action} on {resource}: requires group '{required_group}' (actor groups={list(ident.groups)})"
        append_audit(ident.actor_id, ident.team_space, action, resource, "DENY", detail)
        emit("audit", f"POLICY GATE DENY: {ident.role} blocked from {resource} (missing '{required_group}')")
        return PolicyDecision(
            allowed=False,
            actor_id=ident.actor_id,
            role=ident.role,
            team_space=ident.team_space,
            groups=ident.groups,
            reason=detail,
            fallback_owner=fallback,
        )

    append_audit(ident.actor_id, ident.team_space, action, resource, "ALLOW", f"Authorized {action} on {resource}")
    return ident


def check_query_guardrails(actor_id: str, question: str) -> PolicyDecision | None:
    """Detect restricted commercial/vendor queries for unauthorized roles and return graceful fallback."""
    ident = resolve_identity(actor_id)
    if VENDOR_PRICING_RE.search(question) and "vendor_pricing" not in ident.groups:
        detail = "Restricted vendor pricing & commercial budget requires CEO / Leadership clearance."
        append_audit(ident.actor_id, ident.team_space, "query_vendor_pricing", "vendor_pricing", "DENY", detail)
        emit("audit", f"FAIL-CLOSED FALLBACK: {ident.role} vendor pricing query routed to CEO / Leadership")
        return PolicyDecision(
            allowed=False,
            actor_id=ident.actor_id,
            role=ident.role,
            team_space=ident.team_space,
            groups=ident.groups,
            reason=detail,
            fallback_owner="CEO / Leadership (or Engineering Lead)",
        )
    if EXEC_STRATEGY_RE.search(question) and "exec_strategy" not in ident.groups:
        detail = "Restricted executive governance scope requires CEO / Leadership clearance."
        append_audit(ident.actor_id, ident.team_space, "query_exec_strategy", "exec_strategy", "DENY", detail)
        return PolicyDecision(
            allowed=False,
            actor_id=ident.actor_id,
            role=ident.role,
            team_space=ident.team_space,
            groups=ident.groups,
            reason=detail,
            fallback_owner="CEO / Leadership",
        )
    return None


def enforce_human_approver(actor_id: str, stage_name: str, allowed_actors: Iterable[str]) -> PolicyDecision:
    """Ensure only an authorized human persona (never an AI agent) signs off on baseline writes."""
    if AI_APPROVAL_RE.match(actor_id):
        append_audit(actor_id, "automation", "human_signoff", stage_name, "DENY", "AI agents are forbidden from approving")
        raise PermissionError("Human Governance Boundary: AI agents cannot approve baseline changes.")
    ident = resolve_identity(actor_id)
    if actor_id not in set(allowed_actors) and stage_name not in set(user(actor_id).get("can_approve_stages", [])):
        append_audit(ident.actor_id, ident.team_space, "human_signoff", stage_name, "DENY", f"Role {ident.role} not authorized for {stage_name}")
        raise PermissionError(f"Fail-closed: {ident.role} is not an authorized approver for '{stage_name}'")
    append_audit(ident.actor_id, ident.team_space, "human_signoff", stage_name, "ALLOW", f"Human sign-off authorized for {stage_name}")
    return ident
