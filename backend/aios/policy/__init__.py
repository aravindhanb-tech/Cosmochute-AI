"""Layer 6: policy-as-code authorization for every tool call.

Two independent checks, both fail-closed, combined by Cedar:
  1. Relationship (OpenFGA model in openfga_model.fga): user -> agent -> tool. The user must delegate to the calling
     agent, and their own delegated credential must cover the tool's source. Evaluated in-process by LocalRelations;
     a real OpenFGA store is used instead when OPENFGA_API_URL and OPENFGA_STORE_ID are set.
  2. Cedar (cedar/cosmo.cedarschema + cedar/tool_calls.cedar), evaluated in-process with cedarpy. The relationship
     result is passed in as context, so one Cedar decision covers levels (READ/DRAFT/WRITE), the user's own request,
     cross-user calls, missing credentials and missing relationships.

Every decision is audited with the exact Cedar policy id(s) that decided it. Any error -> deny ("cosmo.fail-closed").
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("cosmo.policy")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SCHEMA_FILE = HERE / "cedar" / "cosmo.cedarschema"
POLICY_DIR = HERE / "cedar"
FAIL_CLOSED = "cosmo.fail-closed"
DEFAULT_AGENT = "cosmo"
_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {}


@dataclass
class Decision:
    allowed: bool
    action: str
    tool: str
    policy_ids: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    relationship: bool = False
    engine: str = "cedar"

    @property
    def policy_id(self) -> str:
        return ",".join(self.policy_ids) or ("cosmo.default-deny" if not self.allowed else "")


# ---------------------------------------------------------------- relationship check (OpenFGA model, local or remote)

def _db() -> sqlite3.Connection:
    path = Path(os.getenv("COSMO_POLICY_DB") or (ROOT / "state" / "policy.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path))
    c.execute("create table if not exists fga_tuples (user text, relation text, object text, primary key (user, relation, object))")
    return c


def write_tuple(user: str, relation: str, obj: str) -> None:
    """Store an explicit relationship, e.g. user:<oid> delegator agent:<external-agent> (local evaluator only)."""
    with _LOCK, _db() as c:
        c.execute("insert or ignore into fga_tuples values (?, ?, ?)", (user, relation, obj))


def delete_tuple(user: str, relation: str, obj: str) -> None:
    with _LOCK, _db() as c:
        c.execute("delete from fga_tuples where user=? and relation=? and object=?", (user, relation, obj))


def _stored(user: str, relation: str, obj: str) -> bool:
    with _LOCK, _db() as c:
        return c.execute("select 1 from fga_tuples where user=? and relation=? and object=?", (user, relation, obj)).fetchone() is not None


def user_ref(principal: Any) -> str:
    return f"user:{getattr(principal, 'oid', '') or getattr(principal, 'actor_id', '')}"


def source_of(tool: str) -> str:
    from backend.aios import gate

    t = gate.REGISTRY.get(tool)
    return (getattr(t, "source", "") or tool.split(".")[0]).lower()


class LocalRelations:
    """In-process evaluator of openfga_model.fga. Tuples come from live facts (a signed-in user delegates to Cosmo; a
    source is connected when the user's own credential covers it) plus explicit stored tuples (external agents)."""

    name = "local"

    def check(self, principal: Any, tool: str, agent: str = DEFAULT_AGENT, tier: str = "READ") -> bool:
        from backend.aios import capabilities

        user = user_ref(principal)
        delegates = (agent == DEFAULT_AGENT and bool(getattr(principal, "oid", "") or getattr(principal, "actor_id", ""))) \
            or _stored(user, "delegator", f"agent:{agent}")
        connected = capabilities.credential_covers(principal, tool, tier)
        return bool(delegates and connected)


class RemoteRelations:
    """A real OpenFGA store: tool:<name>#can_call@user:<oid>, with the agent passed as a contextual tuple."""

    name = "openfga"

    def __init__(self, url: str, store: str, model: str = ""):
        from openfga_sdk.client import ClientConfiguration
        from openfga_sdk.sync import OpenFgaClient

        self.client = OpenFgaClient(ClientConfiguration(api_url=url, store_id=store, authorization_model_id=model or None))

    def check(self, principal: Any, tool: str, agent: str = DEFAULT_AGENT) -> bool:
        from openfga_sdk.client.models import ClientCheckRequest, ClientTuple

        user = user_ref(principal)
        ctx = [ClientTuple(user=f"agent:{agent}", relation="agent", object=f"tool:{tool}")]
        res = self.client.check(ClientCheckRequest(user=user, relation="can_call", object=f"tool:{tool}", contextual_tuples=ctx))
        return bool(getattr(res, "allowed", False))


def relations() -> Any:
    url, store = os.getenv("OPENFGA_API_URL", "").strip(), os.getenv("OPENFGA_STORE_ID", "").strip()
    key = f"rel:{url}:{store}"
    if key not in _CACHE:
        _CACHE[key] = RemoteRelations(url, store, os.getenv("OPENFGA_MODEL_ID", "").strip()) if url and store else LocalRelations()
    return _CACHE[key]


# ---------------------------------------------------------------- Cedar

def _load() -> tuple[str, list[str], str]:
    """(policy text, policy ids in source order, schema). Validated against the schema once per process."""
    if "cedar" in _CACHE:
        return _CACHE["cedar"]
    import cedarpy

    text = "\n".join(p.read_text("utf-8") for p in sorted(POLICY_DIR.glob("*.cedar")))
    ids = re.findall(r'@id\("([^"]+)"\)', text)
    schema = SCHEMA_FILE.read_text("utf-8")
    res = cedarpy.validate_policies(text, schema)
    if not getattr(res, "validation_passed", False):
        raise RuntimeError(f"Cedar policies don't match the schema: {getattr(res, 'errors', res)}")
    _CACHE["cedar"] = (text, ids, schema)
    return _CACHE["cedar"]


def policy_ids() -> list[str]:
    return list(_load()[1])


def _ids(reasons: list[str], ids: list[str]) -> list[str]:
    out = []
    for r in reasons or []:
        m = re.fullmatch(r"policy(\d+)", str(r))
        out.append(ids[int(m.group(1))] if m and int(m.group(1)) < len(ids) else str(r))
    return out


def authorize(principal: Any, tool: str, *, tier: str, actor_id: str, provenance: str, agent: str = DEFAULT_AGENT) -> Decision:
    """One fail-closed decision for one tool call, audited with the deciding policy id(s)."""
    from backend.aios import observability as obs

    with obs.span("authz.check", obs.GUARDRAIL, tool__name=tool, authz__action=tier, authz__agent=agent) as sp:
        try:
            d = _decide(principal, tool, tier=tier, actor_id=actor_id, provenance=provenance, agent=agent)
        except Exception as e:                                   # any failure is a deny
            log.warning("authorization failed closed: %s", type(e).__name__)
            d = Decision(False, tier, tool, [FAIL_CLOSED], [type(e).__name__])
        sp.set_attribute("authz.decision", "ALLOW" if d.allowed else "DENY")
        sp.set_attribute("authz.policy_id", d.policy_id)
        sp.set_attribute("authz.relationship", d.relationship)
        sp.set_attribute("authz.engine", d.engine)
        _audit(principal, actor_id, d)
        return d


def _decide(principal: Any, tool: str, *, tier: str, actor_id: str, provenance: str, agent: str) -> Decision:
    import cedarpy

    text, ids, schema = _load()
    rel = relations()
    related = bool(rel.check(principal, tool, agent, tier) if isinstance(rel, LocalRelations) else rel.check(principal, tool, agent))
    from backend.aios import capabilities

    has_cred = capabilities.credential_covers(principal, tool, tier)
    caller = str(getattr(principal, "actor_id", "") or "")
    tiers = sorted(getattr(t, "value", str(t)) for t in (getattr(principal, "tiers", None) or ()))
    uid = user_ref(principal).split(":", 1)[1]
    request = {"principal": f'Cosmo::User::"{uid}"', "action": f'Cosmo::Action::"{tier}"', "resource": f'Cosmo::Tool::"{tool}"',
               "context": {"provenance": str(provenance), "on_behalf_of": str(actor_id), "caller": caller,
                           "has_credential": has_cred, "relationship": related, "agent": agent}}
    from backend.aios import gate

    t = gate.REGISTRY.get(tool)
    entities = [
        {"uid": {"type": "Cosmo::User", "id": uid}, "attrs": {"tiers": tiers, "signed_in": bool(uid)}, "parents": []},
        {"uid": {"type": "Cosmo::Tool", "id": tool},
         "attrs": {"tier": getattr(getattr(t, "tier", None), "value", "unknown"), "source": source_of(tool),
                   "workflow_stage": tool in gate.WORKFLOW_STAGEABLE}, "parents": []},
    ]
    res = cedarpy.is_authorized(request, text, entities, schema=schema)
    diag = getattr(res, "diagnostics", None)
    errors = list(getattr(diag, "errors", []) or [])
    allowed = bool(getattr(res, "allowed", False)) and not errors
    pids = _ids(list(getattr(diag, "reasons", []) or []), ids)
    if errors:
        pids = pids or [FAIL_CLOSED]
    return Decision(allowed, tier, tool, pids, [str(e) for e in errors][:3], related, f"cedar+{rel.name}")


def _audit(principal: Any, actor_id: str, d: Decision) -> None:
    try:
        from backend.core.store import append_audit

        who = getattr(principal, "audit_id", "") or actor_id or "anonymous"
        append_audit(who, "aios", f"authz:{d.tool}", d.tool, "ALLOW" if d.allowed else "DENY",
                     json.dumps({"policy": d.policy_id, "action": d.action, "engine": d.engine})[:200])
    except Exception:                                            # audit trouble never flips a decision
        log.exception("policy audit failed")


def deny_message(d: Decision) -> str:
    """Plain words for the person (no internal jargon); the policy id stays in the audit log."""
    ids = set(d.policy_ids)
    if "cosmo.forbid.cross-user" in ids:
        return "That request is for a different signed-in person, so I can't run it."
    if "cosmo.forbid.missing-credential" in ids or "cosmo.forbid.no-relationship" in ids:
        return "That app isn't connected for your account right now. Connect it under Connected tools and ask again."
    if FAIL_CLOSED in ids:
        return "I couldn't confirm you're allowed to do that, so I stopped."
    return ""
