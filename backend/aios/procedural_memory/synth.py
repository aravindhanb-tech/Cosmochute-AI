"""Layer 2, workflow synthesis: a deterministic parser (no model in the loop) turns a verified successful
trace into its decisive path.

  * failed, denied and errored calls are dropped (dead ends);
  * an attempt superseded by a later call to the same target is dropped (a detour: e.g. a 14-day search
    that came back empty and was widened to 30 days keeps only the 30-day call);
  * what remains is stored with explicit preconditions (live state required before it may fire),
    postconditions (live state checked after it ran), the verification check and exit code, and governance
    metadata: owner, version, expiry.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from typing import Any

from backend.aios.procedural_memory import store

DEFAULT_TTL_DAYS = 90


def decisive_path(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    good = [c for c in calls if c["status"] in ("ok", "drafted", "approval_required")]
    last_for: dict[str, int] = {}
    for c in good:
        last_for[c["target"]] = c["seq"]
    return [c for c in good if last_for[c["target"]] == c["seq"]]


def _preconditions(step: dict[str, Any]) -> list[dict[str, Any]]:
    from backend.aios import m365_tools

    tool, target = step["tool"], step["target"]
    src = target.split(":", 1)[0]
    if tool in m365_tools.TOOL_CAPS:
        # at least the first capability (e.g. the chat list) must be granted on the live token
        cap, label = m365_tools.TOOL_CAPS[tool][0]
        return [{"kind": "microsoft_capability", "capability": cap, "label": label, "for": target}]
    if src in ("github", "waypoint"):
        return [{"kind": "connector", "name": src, "for": target}]
    if src in ("documents", "identity", "calendar", "teams"):
        return [{"kind": "connector", "name": "microsoft", "for": target}]
    return []


def _postconditions(step: dict[str, Any]) -> dict[str, Any]:
    keys = [part.split("=", 1)[0] for part in (step.get("result") or "").split("; ") if "=" in part
            and part.split("=", 1)[0] not in ("window", "missing")]
    expect = "approval_required" if step["status"] == "approval_required" else ("drafted" if step["status"] == "drafted" else "ok")
    return {"target": step["target"], "expect_status": expect, "result_keys": keys}


def synthesize(trace: dict[str, Any], owner_oid: str) -> dict[str, Any] | None:
    """Procedure from one trace row (as saved by TraceRecorder.save), or None when it isn't a verified success."""
    if trace["exit_code"] not in (0, 3):
        return None
    path = decisive_path(trace["calls"])
    if not path:
        return None
    steps = [{"target": c["target"], "tool": c["tool"], "tier": c["tier"], "describes": c.get("describes", ""),
              "const_args": c["args"], "slots": c["slots"]} for c in path]
    pre: list[dict[str, Any]] = []
    for c in path:
        for p in _preconditions(c):
            if p not in pre:
                pre.append(p)
    ttl = int(os.environ.get("COSMO_PROCEDURE_TTL_DAYS", DEFAULT_TTL_DAYS) or DEFAULT_TTL_DAYS)
    return {"intent": trace["intent"], "intent_key": trace["intent_key"], "name": trace["intent"][:80],
            "steps": steps, "preconditions": pre, "postconditions": [_postconditions(c) for c in path],
            "verification": {"check": "every decisive step reached its expected status and the answer rendered",
                             "exit_code": trace["exit_code"]},
            "owner_oid": owner_oid, "expires_at": (dt.datetime.now() + dt.timedelta(days=ttl)).strftime("%Y-%m-%d %H:%M:%S"),
            "dropped": len(trace["calls"]) - len(path), "empty_final": any(c.get("empty") for c in path)}


def upsert(proc: dict[str, Any]) -> dict[str, Any]:
    """New procedure, a re-verification of the same path (verified_runs + 1, expiry extended), or a new
    version when the decisive path changed."""
    from backend.aios import index
    from backend.core.store import now

    ts = now()
    with store.LOCK, store.conn() as c:
        old = c.execute("select * from pm_procedures where intent_key = ?", (proc["intent_key"],)).fetchone()
        steps_json = json.dumps(proc["steps"], sort_keys=True)
        if old and old["steps_json"] == steps_json:
            c.execute("""update pm_procedures set verified_runs = verified_runs + 1, expires_at = ?, status = 'verified', updated_at = ?
                         where procedure_id = ?""", (proc["expires_at"], ts, old["procedure_id"]))
            pid, version, change = old["procedure_id"], old["version"], "reverified"
        elif old and proc.get("empty_final"):
            # a run that found nothing never replaces a verified path that did (no regression by narrower search)
            pid, version, change = old["procedure_id"], old["version"], "kept"
        elif old:
            version = old["version"] + 1
            c.execute("""update pm_procedures set steps_json = ?, preconditions_json = ?, postconditions_json = ?, verification_json = ?,
                         version = ?, expires_at = ?, status = 'verified', verified_runs = 1, updated_at = ? where procedure_id = ?""",
                      (steps_json, json.dumps(proc["preconditions"]), json.dumps(proc["postconditions"]),
                       json.dumps(proc["verification"]), version, proc["expires_at"], ts, old["procedure_id"]))
            pid, change = old["procedure_id"], "new_version"
        else:
            pid, version, change = "proc_" + uuid.uuid4().hex[:16], 1, "created"
            c.execute("""insert into pm_procedures (procedure_id, intent, intent_key, name, steps_json, preconditions_json,
                         postconditions_json, verification_json, owner_oid, version, expires_at, vec, created_at, updated_at)
                         values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (pid, proc["intent"], proc["intent_key"], proc["name"], steps_json, json.dumps(proc["preconditions"]),
                       json.dumps(proc["postconditions"]), json.dumps(proc["verification"]), proc["owner_oid"], 1,
                       proc["expires_at"], json.dumps(index.embed(proc["intent"])), ts, ts))
            c.execute("insert into pm_procedures_fts (procedure_id, intent, name) values (?,?,?)", (pid, proc["intent"], proc["name"]))
        c.commit()
    return {"procedure_id": pid, "version": version, "change": change}


def retire_expired() -> int:
    from backend.core.store import now

    with store.LOCK, store.conn() as c:
        n = c.execute("update pm_procedures set status = 'retired' where status = 'verified' and expires_at < ?",
                      (now(),)).rowcount
        c.commit()
    return n
