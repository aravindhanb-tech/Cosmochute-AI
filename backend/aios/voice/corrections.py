"""Correction preview events (accept / edit / undo). They feed the training set only when learning is on
(the procedural-memory consent switch is 'on'); otherwise nothing is stored. Text is scrubbed first:
emails, links, local paths, long ids and people's names never reach the store."""

from __future__ import annotations

import re
import uuid
from typing import Any

from backend.aios.db import LOCK, conn

ACTIONS = ("accept", "edit", "undo")
_SQL = """create table if not exists aios_correction_events (
  event_id text primary key, at text not null, actor_audit_id text not null, input text not null,
  original text not null, corrected text not null, final text not null, action text not null, source text not null)"""


def scrub(text: str) -> str:
    from backend.aios import agent
    from backend.aios.procedural_memory import scrub as pm_scrub

    t = pm_scrub.scrub_text(text or "")
    person = agent.person_arg(t)
    if person:
        t = re.sub(re.escape(person), "{person}", t, flags=re.I)
    return t[:500]


def record(principal: Any, original: str, corrected: str, final: str, action: str, source: str, input_mode: str) -> dict[str, Any]:
    from backend.aios.procedural_memory import store as pm_store
    from backend.core.store import now

    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
    if pm_store.get_mode() != "on":
        return {"stored": False, "reason": "learning is off"}
    eid = uuid.uuid4().hex[:20]
    with LOCK, conn() as c:
        c.execute(_SQL)
        c.execute("""insert into aios_correction_events (event_id, at, actor_audit_id, input, original, corrected, final, action, source)
                     values (?,?,?,?,?,?,?,?,?)""",
                  (eid, now(), principal.audit_id, "voice" if input_mode == "voice" else "typed", scrub(original), scrub(corrected),
                   scrub(final), action, source if source in ("rules", "slm") else "rules"))
        c.commit()
    return {"stored": True, "event_id": eid}


def rows(limit: int = 5000) -> list[dict[str, Any]]:
    with conn() as c:
        c.execute(_SQL)
        return [dict(r) for r in c.execute("select * from aios_correction_events order by at limit ?", (limit,)).fetchall()]
