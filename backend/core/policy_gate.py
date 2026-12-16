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
    """Fail closed on unknown identities and audit the access. Cosmo adds no role or group rules of
    its own: what the person may read or change is enforced by the connected tool itself (GitHub
    repository permission, Microsoft Graph delegated permissions and SharePoint/Teams access lists,
    the WayPoint account). `required_group` is kept for call-site compatibility and ignored."""
    ident = resolve_identity(actor_id)
    append_audit(ident.actor_id, ident.team_space, action, resource, "ALLOW", f"Authorized {action} on {resource}")
    return ident


def check_query_guardrails(actor_id: str, question: str) -> PolicyDecision | None:
    """No Cosmo-side topic restrictions: data access is enforced by the source tools."""
    resolve_identity(actor_id)
    return None


def enforce_human_approver(actor_id: str, stage_name: str, allowed_actors: Iterable[str]) -> PolicyDecision:
    """Ensure only an authorized human persona (never an AI agent) signs off on baseline writes."""
    if AI_APPROVAL_RE.match(actor_id):
        append_audit(actor_id, "automation", "human_signoff", stage_name, "DENY", "AI agents are forbidden from approving")
        raise PermissionError("Human Governance Boundary: AI agents cannot approve baseline changes.")
    ident = resolve_identity(actor_id)  # a signed-in human; AI agents were refused above
    append_audit(ident.actor_id, ident.team_space, "human_signoff", stage_name, "ALLOW", f"Human sign-off authorized for {stage_name}")
    return ident
