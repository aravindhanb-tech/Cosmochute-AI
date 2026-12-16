"""Governed procedural memory: every saved skill has an owner and an expiry date. Only verified,
unexpired skills may be replayed deterministically; expired skills are retired automatically."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any

from backend.aios.db import LOCK, conn
from backend.core.store import append_audit, now

DEFAULT_TTL_DAYS = 90
PROMOTE_AFTER = 3


def save(actor_id: str, owner_oid: str, name: str, trigger: str, steps: list[dict[str, Any]],
         ttl_days: int = DEFAULT_TTL_DAYS) -> dict[str, Any]:
    if not steps:
        raise ValueError("A skill needs at least one step")
    if not 1 <= ttl_days <= 365:
        raise ValueError("Skill expiry must be 1-365 days")
    sid = "SK-" + hashlib.sha256(f"{trigger.lower().strip()}|{json.dumps(steps, sort_keys=True)}".encode()).hexdigest()[:12]
    exp = (dt.datetime.now() + dt.timedelta(days=ttl_days)).strftime("%Y-%m-%d %H:%M:%S")
    ts = now()
    with LOCK, conn() as c:
        c.execute("""insert into aios_skills (skill_id, name, trigger, steps_json, owner, owner_oid, expires_at, created_at, updated_at)
                     values (?,?,?,?,?,?,?,?,?)
                     on conflict(skill_id) do update set expires_at = excluded.expires_at, updated_at = excluded.updated_at""",
                  (sid, name[:120], trigger[:300], json.dumps(steps), actor_id, owner_oid, exp, ts, ts))
        c.commit()
    append_audit(f"entra:{owner_oid}", "aios", "skill_save", sid, "ALLOW", f"owner=entra:{owner_oid}; expires {exp}")
    return {"skill_id": sid, "expires_at": exp, "owner": f"entra:{owner_oid}", "status": "candidate"}


def record_run(skill_id: str, ok: bool) -> None:
    with LOCK, conn() as c:
        col = "verified_runs" if ok else "failed_runs"
        c.execute(f"update aios_skills set {col} = {col} + 1, updated_at = ? where skill_id = ?", (now(), skill_id))
        c.execute("""update aios_skills set status = 'verified' where skill_id = ? and status = 'candidate'
                     and verified_runs >= ? and failed_runs = 0""", (skill_id, PROMOTE_AFTER))
        if not ok:
            c.execute("update aios_skills set status = 'candidate' where skill_id = ?", (skill_id,))
        c.commit()


def retire_expired() -> int:
    with LOCK, conn() as c:
        n = c.execute("update aios_skills set status = 'retired' where status != 'retired' and expires_at < ?", (now(),)).rowcount
        c.commit()
    return n


def replayable(trigger: str) -> dict[str, Any] | None:
    retire_expired()
    with conn() as c:
        r = c.execute("""select * from aios_skills where status = 'verified' and lower(trigger) = ? and expires_at >= ?""",
                      (trigger.lower().strip(), now())).fetchone()
    return {**dict(r), "steps": json.loads(r["steps_json"])} if r else None


def list_skills() -> list[dict[str, Any]]:
    retire_expired()
    with conn() as c:
        return [{k: v for k, v in dict(r).items() if k != "steps_json"} for r in c.execute("select * from aios_skills order by updated_at desc")]
