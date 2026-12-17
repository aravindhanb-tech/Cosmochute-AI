"""Signed-in principal, taken straight from Microsoft Entra ID credentials.

There are no Cosmo roles, no role assignments and no job-title mappings. Authorization comes from:

  1. The source tools themselves: every Graph call runs under the person's delegated token, so
     SharePoint, Teams and Calendar enforce their own permissions. GitHub enforces the connected
     token's repository permission. WayPoint enforces project membership and its own user role.
  2. Entra claims used as-is: `oid`, `tid`, the app roles on the token (`roles`) and security
     groups (`groups` claim, or /me/transitiveMemberOf when the token has an overage or no claim).
     They become principal ids ("user:<oid>", "group:<id>", "tenant:<tid>") that are matched
     against access lists mirrored from the source tools. Nothing is translated.
  3. Optional Entra app roles: if the app registration defines app roles whose value is Read,
     Draft or Write (optionally namespaced, e.g. "Cosmo.Write") and the token carries any of them,
     those cap the action tiers. If the token carries no such app role, every tier is available
     and each source enforces its own permission (WRITE still needs two-step human approval).

Profile fields (jobTitle, department) from /me are session context and audit detail only; they
never grant or deny anything.

Fail-closed: no Microsoft session, an account outside MICROSOFT_ALLOWED_ACCOUNTS, or no oid -> deny.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from backend.core.config import load_env


class Tier(str, Enum):
    READ = "READ"
    DRAFT = "DRAFT"
    WRITE = "WRITE"


ALL_TIERS = frozenset(Tier)


class IdentityDenied(PermissionError):
    pass


@dataclass(frozen=True)
class Principal:
    actor_id: str
    oid: str
    tenant_id: str
    upn: str = ""
    mail: str = ""                      # the Microsoft profile's mail address (may differ from the sign-in name)
    display_name: str = ""
    job_title: str = ""
    department: str = ""
    preferred_language: str = ""      # the Entra profile's preferredLanguage (e.g. de-DE), when set
    app_roles: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    group_source: str = "none"          # claim | graph | unavailable | none
    tiers: frozenset[Tier] = field(default_factory=lambda: ALL_TIERS)
    tier_source: str = "source_tools"   # entra_app_roles | source_tools
    extra_ids: tuple[str, ...] = ()     # e.g. "github:<owner/repo>" when the GitHub connection can read it

    @property
    def ids(self) -> frozenset[str]:
        """Principal ids used to match source-mirrored access lists."""
        out = {f"user:{self.oid}"} if self.oid else set()
        if self.upn:
            out.add(f"upn:{self.upn.lower()}")
        if self.tenant_id:
            out.add(f"tenant:{self.tenant_id}")
        out |= {f"group:{g}" for g in self.groups}
        out |= set(self.extra_ids)
        return frozenset(out)

    @property
    def audit_id(self) -> str:
        return f"entra:{self.oid}"

    @property
    def label(self) -> str:
        bits = [b for b in (self.job_title, self.department) if b]
        return " · ".join(bits) or "Signed-in account"

    def describe(self) -> dict[str, Any]:
        return {"oid": self.oid, "tenant_id": self.tenant_id, "upn": self.upn, "display_name": self.display_name,
                "job_title": self.job_title, "department": self.department,
                "app_roles": list(self.app_roles), "groups": len(self.groups), "group_source": self.group_source,
                "tiers": sorted(t.value for t in self.tiers), "tier_source": self.tier_source,
                "principal_ids": sorted(i for i in self.ids if not i.startswith("group:"))}


_TIER_ROLE = re.compile(r"(?:^|[.:/_-])(read|draft|write)$", re.I)


def tiers_from_app_roles(app_roles: list[str] | tuple[str, ...]) -> tuple[frozenset[Tier], str]:
    """Entra app roles on the token, evaluated as-is: a role value ending in Read/Draft/Write caps the tiers."""
    hits = {m.group(1).upper() for r in app_roles for m in [_TIER_ROLE.search(str(r))] if m}
    if not hits:
        return ALL_TIERS, "source_tools"
    return frozenset(Tier(h) for h in hits), "entra_app_roles"


def _allowed_accounts() -> set[str]:
    load_env()
    return {a.strip().lower() for a in os.environ.get("MICROSOFT_ALLOWED_ACCOUNTS", "").split(",") if a.strip()}


_PROFILE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_PROFILE_TTL = 600


def _graph_profile(actor_id: str, session: dict[str, Any]) -> dict[str, Any]:
    """/me profile + group membership, cached per Microsoft session for 10 minutes."""
    from backend.connectors import ms_oauth

    key = str(session.get("msid") or "")
    hit = _PROFILE_CACHE.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    prof: dict[str, Any] = {}
    try:
        prof = ms_oauth.graph(actor_id, "GET", "/me?$select=id,userPrincipalName,mail,displayName,jobTitle,department,preferredLanguage")
    except Exception:
        prof = {}
    groups: list[str] = list(session.get("entra_groups") or [])
    source = "claim" if groups and not session.get("groups_overage") else "none"
    if not groups or session.get("groups_overage"):
        try:
            res = ms_oauth.graph(actor_id, "GET", "/me/transitiveMemberOf/microsoft.graph.group?$select=id&$top=999")
            groups = [g["id"] for g in res.get("value", []) if g.get("id")]
            source = "graph"
        except Exception:
            source = "unavailable"  # missing GroupMember.Read.All: group-scoped content simply stays hidden
    out = {"profile": prof, "groups": groups, "group_source": source}
    _PROFILE_CACHE[key] = (time.time() + _PROFILE_TTL, out)
    return out


def _github_ids() -> tuple[str, ...]:
    """The GitHub connection is a principal for the connected repository only if GitHub grants it access."""
    try:
        from backend.connectors import github_actions, github_client
        from backend.core.config import get_config

        out: tuple[str, ...] = ()
        if github_client.configured() and github_actions.repo_permission():
            out += (f"github:{get_config().github_repo}",)
    except Exception:
        out = ()
    try:
        from backend.connectors import gitlab_client

        # GitLab decides: Reporter (20) or more on the project means this connection can read it.
        if gitlab_client.configured() and gitlab_client.access_level() >= gitlab_client.REPORTER:
            out += (f"gitlab:{gitlab_client.project()}",)
    except Exception:
        pass
    return out


def principal_from_claims(actor_id: str, *, oid: str, tenant_id: str, upn: str, app_roles: list[str] | None = None,
                          groups: list[str] | None = None, group_source: str = "claim", profile: dict[str, Any] | None = None,
                          extra_ids: tuple[str, ...] = ()) -> Principal:
    """Pure constructor (used by resolve_principal and by tests). Fails closed."""
    upn = (upn or "").strip().lower()
    allowed = _allowed_accounts()
    if not ({upn, (oid or "").lower()} & allowed):
        raise IdentityDenied("Fail-closed: this account is not in MICROSOFT_ALLOWED_ACCOUNTS.")
    if not oid:
        raise IdentityDenied("Fail-closed: the Microsoft token has no object id (oid).")
    tiers, tier_source = tiers_from_app_roles(app_roles or [])
    profile = profile or {}
    return Principal(actor_id=actor_id, oid=oid, tenant_id=tenant_id or "", upn=upn,
                     mail=str(profile.get("mail") or "").strip().lower(),
                     display_name=str(profile.get("displayName") or ""), job_title=str(profile.get("jobTitle") or ""),
                     department=str(profile.get("department") or ""), preferred_language=str(profile.get("preferredLanguage") or "")[:20], app_roles=tuple(app_roles or ()),
                     groups=tuple(groups or ()), group_source=group_source, tiers=tiers, tier_source=tier_source,
                     extra_ids=extra_ids)


def resolve_principal(actor_id: str) -> Principal:
    """The signed-in human behind this request, from the sealed delegated Microsoft session."""
    from backend.connectors import ms_oauth

    try:
        session = ms_oauth.current_session(actor_id)
    except PermissionError as e:
        raise IdentityDenied("Fail-closed: sign in with Microsoft first.") from e
    extra = _graph_profile(actor_id, session)
    prof = extra["profile"]
    oid = str(session.get("oid") or prof.get("id") or "")
    upn = str(session.get("ms_email") or prof.get("userPrincipalName") or "")
    return principal_from_claims(actor_id, oid=oid, tenant_id=str(session.get("tenant_id") or ""), upn=upn,
                                 app_roles=list(session.get("app_roles") or []), groups=extra["groups"],
                                 group_source=extra["group_source"], profile=prof, extra_ids=_github_ids())


def visible(acl: list[str] | tuple[str, ...] | None, principal_ids: frozenset[str] | set[str]) -> bool:
    """Fail-closed ACL check: an empty or missing access list means nobody can see it."""
    return bool(acl) and bool(set(acl) & set(principal_ids))
