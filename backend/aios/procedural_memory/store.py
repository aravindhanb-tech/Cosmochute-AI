"""Procedural-memory tables. SQLite locally (same database as the AIOS layer); the same shapes are in
infra/aws/schema_aurora_pgvector.sql for Aurora PostgreSQL + pgvector (`vec` -> vector column)."""

from __future__ import annotations

import os
from typing import Any

from backend.aios.db import LOCK, conn as aios_conn

SCHEMA = """
create table if not exists pm_traces (            -- Layer 1: one scrubbed record per agent run
  trace_id text primary key,
  actor_audit_id text not null,                   -- entra:<oid> (never an email)
  intent text not null,                           -- scrubbed intent template ("who mentioned me in {window}")
  intent_key text not null,                       -- sha256(intent)[:24]
  calls_json text not null,                       -- ordered [{seq, tool, target, tier, args(allow-listed), status, result, ms, retry}]
  touched_json text not null default '[]',        -- [{type, ref_hash}] objects read or changed
  checks_json text not null default '[]',         -- verification checks with outcome
  exit_code integer not null,                     -- 0 success | 1 partial | 2 failed | 3 waiting for approval
  memory_used integer not null default 0,         -- 1 when a procedure was replayed for this run
  procedure_id text,
  tool_calls integer not null default 0,
  tokens integer not null default 0,
  ms real not null default 0,
  created_at text not null
);
create index if not exists ix_pm_traces_intent on pm_traces(intent_key);

create table if not exists pm_procedures (        -- Layer 2: decisive path of verified runs
  procedure_id text primary key,
  intent text not null,
  intent_key text not null unique,
  name text not null,
  steps_json text not null,                       -- [{target, tool, tier, const_args, slots}]
  preconditions_json text not null,               -- live state required before replay
  postconditions_json text not null,              -- live state checked after replay
  verification_json text not null,                -- {"check": "...", "exit_code": 0}
  owner_oid text not null,
  version integer not null default 1,
  expires_at text not null,
  status text not null default 'verified',        -- verified | retired
  verified_runs integer not null default 1,
  failed_runs integer not null default 0,
  vec text not null default '[]',
  created_at text not null,
  updated_at text not null
);
create virtual table if not exists pm_procedures_fts using fts5(procedure_id unindexed, intent, name);

create table if not exists pm_edges (             -- Layer 3: procedure graph
  src text not null, dst text not null, rel text not null,   -- shares_prefix | uses_subskill
  detail text not null default '',
  primary key (src, dst, rel)
);
create table if not exists pm_subskills (
  subskill_id text primary key,
  targets_json text not null,                     -- ordered step targets shared by >= 2 procedures
  used_by integer not null default 0,
  updated_at text not null
);

create table if not exists pm_recalls (           -- Ops ledger: one row per recall, helpful or not
  recall_id text primary key,
  at text not null,
  actor_audit_id text not null,
  intent_key text not null,
  procedure_id text,
  stage text not null,                            -- exact | lexical | semantic | none | timeout | disabled
  mode text not null,                             -- off | read_only | on
  replayed integer not null default 0,
  helped integer not null default 0,
  reason text not null default '',
  tool_calls integer not null default 0, baseline_tool_calls real,
  tokens integer not null default 0, baseline_tokens real,
  ms real not null default 0, baseline_ms real,
  recall_ms real not null default 0
);

create table if not exists pm_settings (key text primary key, value text not null, updated_at text not null);
"""

MODES = ("off", "read_only", "on")


def conn():
    c = aios_conn()
    c.executescript(SCHEMA)
    return c


def get_mode() -> str:
    """Consent switch. 'off': no recall, no recording. 'read_only': recall and replay, nothing new is learned
    (demos, evals). 'on': recall, replay and record. A stored choice wins over COSMO_MEMORY_MODE."""
    with conn() as c:
        r = c.execute("select value from pm_settings where key = 'mode'").fetchone()
    mode = (r["value"] if r else os.environ.get("COSMO_MEMORY_MODE", "on")).strip().lower()
    return mode if mode in MODES else "off"     # unknown value -> off (fail-closed)


def set_mode(mode: str, who: str) -> str:
    from backend.core.store import append_audit, now

    mode = (mode or "").strip().lower()
    if mode not in MODES:
        raise ValueError(f"memory mode must be one of {', '.join(MODES)}")
    with LOCK, conn() as c:
        c.execute("insert into pm_settings (key, value, updated_at) values ('mode', ?, ?) "
                  "on conflict(key) do update set value = excluded.value, updated_at = excluded.updated_at", (mode, now()))
        c.commit()
    append_audit(who, "memory", "consent", "procedural_memory", "ALLOW", f"mode={mode}")
    return mode


def rows(sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
