"""Inter-agent communication bus: compact, schema-validated JSON envelopes between specialist agents.

  orchestrator ─► teams_calendar | rag_researcher | github_fixer | waypoint_checker
Every envelope is validated against ENVELOPE (bus and RLVR rewards use the same schema). An agent may only
call the tools it owns; a request may never exceed its `max_tier`. READ runs, DRAFT runs only when the
user's own words asked for it, and WRITE only ever *stages* a Review and Approve card: the bus has no
commit path. Envelopes are stored scrubbed (allow-listed constants, slot names, counts) for training.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from backend.aios.slm import schema

AGENTS: dict[str, dict[str, Any]] = {
    "teams_calendar": {"prefixes": ("calendar.", "teams.", "access."), "about": "Teams messages, @mentions, meetings, attendees"},
    "rag_researcher": {"prefixes": ("index.", "sharepoint."), "about": "Released documents, briefs and citations"},
    "git_fixer": {"prefixes": ("github.", "gitlab.", "git."), "about": "GitHub PRs and GitLab MRs, issues, CI/CD, diagnoses and draft fixes"},
    "waypoint_checker": {"prefixes": ("waypoint.", "ontology."), "about": "Requirements, change requests, linked impact"},
}
_AGENT_NAMES = ["orchestrator", *AGENTS]
ENVELOPE: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["v", "id", "from_agent", "to_agent", "task", "tool", "args", "constraints", "status", "created_at"],
    "properties": {
        "v": {"type": "integer", "enum": [1]},
        "id": {"type": "string", "pattern": r"^env_[0-9a-f]{16}$"},
        "parent_id": {"type": ["string", "null"]},
        "from_agent": {"type": "string", "enum": _AGENT_NAMES},
        "to_agent": {"type": "string", "enum": _AGENT_NAMES},
        "task": {"type": "string", "enum": ["lookup", "answer", "draft", "change", "check"]},
        "tool": {"type": "string", "pattern": r"^[a-z0-9_]+\.[a-z0-9_]+$", "maxLength": 60},
        "args": {"type": "object"},
        "constraints": {"type": "object", "additionalProperties": False, "required": ["max_tier", "data_class", "input_mode"],
                        "properties": {"max_tier": {"type": "string", "enum": ["READ", "DRAFT", "WRITE"]},
                                       "data_class": {"type": "string", "maxLength": 40},
                                       "input_mode": {"type": "string", "enum": ["text", "voice"]}}},
        "status": {"type": "string", "enum": ["request", "ok", "empty", "staged", "drafted", "denied", "error", "skipped"]},
        "result_summary": {"type": "string", "maxLength": 300},
        "evidence": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 200}},
        "created_at": {"type": "string"},
    },
}
_TIER_RANK = {"READ": 0, "DRAFT": 1, "WRITE": 2}
_TASK_FOR_TIER = {"READ": "lookup", "DRAFT": "draft", "WRITE": "change"}

_SCHEMA_SQL = """create table if not exists aios_bus_messages (
  env_id text primary key, parent_id text, at text not null, actor_audit_id text not null,
  from_agent text not null, to_agent text not null, task text not null, tool text not null,
  args_json text not null, status text not null, result_summary text not null default '', valid integer not null)"""


def agent_for(tool: str) -> str | None:
    return next((a for a, spec in AGENTS.items() if tool.startswith(spec["prefixes"])), None)


def new_envelope(tool: str, args: dict[str, Any], *, tier: str, from_agent: str = "orchestrator", to_agent: str | None = None,
                 parent_id: str | None = None, data_class: str = "general", input_mode: str = "text") -> dict[str, Any]:
    return {"v": 1, "id": f"env_{uuid.uuid4().hex[:16]}", "parent_id": parent_id, "from_agent": from_agent,
            "to_agent": to_agent or agent_for(tool) or "orchestrator", "task": _TASK_FOR_TIER.get(tier, "lookup"), "tool": tool,
            "args": args, "constraints": {"max_tier": tier, "data_class": data_class, "input_mode": input_mode},
            "status": "request", "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def check(env: dict[str, Any]) -> list[str]:
    """Schema errors plus bus rules: the target agent owns the tool; the tool's tier fits max_tier."""
    from backend.aios import gate

    errs = schema.errors(env, ENVELOPE)
    if errs:
        return errs
    tool = gate.REGISTRY.get(env["tool"])
    if tool is None:
        return [f"unknown tool {env['tool']}"]
    if env["to_agent"] != "orchestrator" and agent_for(env["tool"]) != env["to_agent"]:
        errs.append(f"{env['to_agent']} does not own {env['tool']}")
    if _TIER_RANK[tool.tier.value] > _TIER_RANK[env["constraints"]["max_tier"]]:
        errs.append(f"{env['tool']} needs {tool.tier.value}, request allows {env['constraints']['max_tier']}")
    return errs


def reply(req: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import gate

    st = out.get("status") or "error"
    status = {"ok": "ok", "approval_required": "staged", "drafted": "drafted", "denied": "denied", "skipped": "skipped",
              "blocked": "denied"}.get(st, "error")
    summary = gate.summarize(out.get("result")) if st == "ok" else str(out.get("error") or out.get("skipped") or st)
    if status == "ok" and summary.startswith(tuple(f"{k}=0" for k in ("meetings", "mentions", "messages", "items"))):
        status = "empty"
    return {**req, "id": f"env_{uuid.uuid4().hex[:16]}", "parent_id": req["id"], "from_agent": req["to_agent"],
            "to_agent": req["from_agent"], "status": status, "result_summary": summary[:300], "args": {},
            "evidence": _evidence(out.get("result")), "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def _evidence(result: Any) -> list[str]:
    if not isinstance(result, dict):
        return []
    cites = [c.cite if hasattr(c, "cite") else str(c.get("cite", "")) for c in result.get("citations") or []]
    return [c for c in cites if c][:20]


def record(principal_audit_id: str, env: dict[str, Any], valid: bool) -> None:
    from backend.aios.db import LOCK, conn
    from backend.aios.procedural_memory import scrub

    const, slots = scrub.split_args(env.get("args") or {})
    with LOCK, conn() as c:
        c.execute(_SCHEMA_SQL)
        c.execute("""insert or replace into aios_bus_messages (env_id, parent_id, at, actor_audit_id, from_agent, to_agent, task, tool,
                     args_json, status, result_summary, valid) values (?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (env["id"], env.get("parent_id"), env["created_at"], principal_audit_id, env["from_agent"], env["to_agent"],
                   env["task"], env["tool"], json.dumps({"const": const, "slots": slots}), env["status"],
                   scrub.scrub_text(env.get("result_summary", ""))[:300], int(valid)))
        c.commit()


def dispatch(actor_id: str, principal: Any, env: dict[str, Any], q: str) -> dict[str, Any]:
    """Run one handoff envelope under the caller's own credentials and return the reply envelope."""
    from backend.aios import agent, gate, untrusted
    from backend.aios.gate import GateDenied

    errs = check(env)
    record(principal.audit_id, env, not errs)
    if errs:
        rep = {**env, "id": f"env_{uuid.uuid4().hex[:16]}", "parent_id": env.get("id"), "from_agent": "orchestrator",
               "to_agent": env.get("from_agent", "orchestrator") if env.get("from_agent") in _AGENT_NAMES else "orchestrator",
               "status": "denied", "result_summary": "; ".join(errs)[:300], "args": {}, "evidence": []}
        return rep
    tier = gate.REGISTRY[env["tool"]].tier.value
    prov = untrusted.USER_INTENT if tier == "READ" or agent.user_asked_for(env["tool"], q) else untrusted.MODEL
    try:
        out = gate.invoke(actor_id, env["tool"], env["args"], provenance=prov, principal=principal)
    except GateDenied as e:
        out = {"tool": env["tool"], "status": "denied", "error": str(e)}
    except (PermissionError, ValueError) as e:
        out = {"tool": env["tool"], "status": "error", "error": str(e)}
    except Exception as e:  # a source outage must not hide other sources' results
        import logging

        logging.getLogger("cosmo.tools").exception("tool %s failed", env["tool"])
        out = {"tool": env["tool"], "status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}"}
    rep = reply(env, out)
    record(principal.audit_id, rep, True)
    rep["_out"] = out   # in-process only (never stored)
    return rep
