"""Storage for the improvement loop (state/improvement.db), separate from procedural memory and Living Memory.

  improvement_events       one row per captured collaboration event (kind, owner, scrubbed payload, outcome)
  improvement_candidates   candidate playbooks / skills distilled from those events, status pending_review until a
                           person explicitly approves (approved) or rejects them; nothing here is used by recall
  improvement_trajectories verified end-to-end turns recorded for the offline exporter
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

LOCK = threading.Lock()
SCHEMA = """
create table if not exists improvement_events (
  event_id text primary key, kind text not null, owner_audit_id text not null, payload_json text not null,
  outcome_json text not null default '{}', created_at text not null, processed_at text);
create index if not exists improvement_events_owner on improvement_events(owner_audit_id, created_at);
create table if not exists improvement_candidates (
  candidate_id text primary key, kind text not null, pattern_key text not null unique, title text not null,
  body_md text not null, steps_json text not null, status text not null default 'pending_review',
  evidence_count integer not null default 1, owners_json text not null default '[]', created_at text not null,
  updated_at text not null, reviewed_by text, reviewed_at text, review_note text);
create table if not exists improvement_trajectories (
  traj_id text primary key, owner_audit_id text not null, kind text not null, record_json text not null,
  verified integer not null default 0, data_class text not null default '', created_at text not null);
create index if not exists improvement_traj_kind on improvement_trajectories(kind, verified, created_at);
"""


def path() -> Path:
    from backend.core import store

    return Path(store.STATE_DIR) / "improvement.db"


def conn() -> sqlite3.Connection:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def rows(sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args)]


def now() -> str:
    from backend.core.store import now as _now

    return _now()


def dumps(v: Any) -> str:
    return json.dumps(v, default=str, sort_keys=True)
