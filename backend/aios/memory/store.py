"""Storage for Connected Context and Living Memory, kept apart from procedural memory.

  * Aurora PostgreSQL + pgvector when COSMO_MEMORY_DSN (or AURORA_PG_DSN) is a reachable postgresql:// DSN:
    embeddings are `vector(256)` columns searched with cosine distance (`<=>`).
  * otherwise a local SQLite file, state/living_memory.db (no server, no Docker), with the same columns and
    cosine similarity computed in Python.
Procedural memory (pm_* tables, .claude/skills) lives elsewhere and is never written from here.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
from typing import Any, Iterable

from backend.core.config import load_env

DIM = 256

SQLITE_SCHEMA = """
create table if not exists connected_context_entities (
  entity_id text primary key,                  -- sha(owner, source, ref)
  owner_audit_id text not null,                -- entra:<oid> of the person whose own read found it
  kind text not null,                          -- person | teams_chat | document | repository | waypoint_item | meeting | issue | ...
  source text not null,                        -- teams | calendar | sharepoint | github | gitlab | waypoint
  ref text not null,                           -- the connector's own reference (no content)
  title text not null default '',
  url text not null default '',
  required_tool text not null,                 -- the tool that read it: hidden again when the person loses that access
  acl_groups text not null default '[]',       -- Entra group ids allowed besides the owner (team-shared pointers)
  seen_count integer not null default 1,
  first_seen text not null,
  last_seen text not null,
  vec text not null default '[]'
);
create index if not exists ix_cce_owner on connected_context_entities(owner_audit_id, last_seen);

create table if not exists living_memory_items (
  item_id text primary key,
  scope text not null,                         -- user | team
  owner_audit_id text not null,                -- user scope: entra:<oid>; team scope: the Entra group id
  kind text not null,                          -- preference | style | relationship | fact | domain
  subject_key text not null,                   -- the slot this fact fills ("pref:answer_length"); one live value per slot
  statement text not null,                     -- the fact as a short sentence
  value text not null default '',
  confidence real not null default 0.6,
  valid_from text not null,
  superseded_by text,                          -- the item that replaced this one (null = current)
  evidence_count integer not null default 1,
  source_turn text not null default '',        -- hash of the turn it came from (never the text)
  vec text not null default '[]',
  created_at text not null,
  updated_at text not null
);
create index if not exists ix_lmi_owner on living_memory_items(owner_audit_id, subject_key, superseded_by);

create table if not exists living_memory_edges (
  src text not null, dst text not null, rel text not null,   -- supersedes | relates_to | about
  created_at text not null,
  primary key (src, dst, rel)
);
"""

PG_SCHEMA = """
create extension if not exists vector;
create table if not exists connected_context_entities (
  entity_id text primary key, owner_audit_id text not null, kind text not null, source text not null, ref text not null,
  title text not null default '', url text not null default '', required_tool text not null,
  acl_groups jsonb not null default '[]', seen_count integer not null default 1,
  first_seen timestamptz not null, last_seen timestamptz not null, vec vector(256)
);
create index if not exists ix_cce_owner on connected_context_entities(owner_audit_id, last_seen);
create table if not exists living_memory_items (
  item_id text primary key, scope text not null, owner_audit_id text not null, kind text not null, subject_key text not null,
  statement text not null, value text not null default '', confidence real not null default 0.6,
  valid_from timestamptz not null, superseded_by text, evidence_count integer not null default 1,
  source_turn text not null default '', vec vector(256), created_at timestamptz not null, updated_at timestamptz not null
);
create index if not exists ix_lmi_owner on living_memory_items(owner_audit_id, subject_key) where superseded_by is null;
create table if not exists living_memory_edges (
  src text not null, dst text not null, rel text not null, created_at timestamptz not null, primary key (src, dst, rel)
);
"""

_LOCK = threading.RLock()
_DB: dict[str, Any] = {}


def dsn() -> str:
    load_env()
    for k in ("COSMO_MEMORY_DSN", "AURORA_PG_DSN"):
        v = (os.environ.get(k) or "").strip()
        if v.startswith(("postgres://", "postgresql://")):
            return v
    return ""


class DB:
    """A thin connection wrapper: `?` placeholders, rows as dicts, vectors as lists, either backend."""

    def __init__(self) -> None:
        self.kind = "sqlite"
        self.c: Any = None
        url = dsn()
        if url:
            try:
                import psycopg
                from psycopg.rows import dict_row

                self.c = psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=5)
                self.c.execute(PG_SCHEMA)
                self.kind = "postgres"
            except Exception as e:      # unreachable or no pgvector: keep working locally, say why in the log
                logging.getLogger("cosmo.memory").warning("Postgres memory unavailable, using local SQLite: %s", type(e).__name__)
                self.c = None
        if self.c is None:
            from backend.core import store

            store.STATE_DIR.mkdir(parents=True, exist_ok=True)
            self.c = sqlite3.connect(str(store.STATE_DIR / "living_memory.db"), check_same_thread=False)
            self.c.row_factory = sqlite3.Row
            self.c.executescript(SQLITE_SCHEMA)

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.kind == "postgres" else sql

    def vec_param(self, v: list[float]) -> Any:
        return ("[" + ",".join(f"{x:.5f}" for x in v) + "]") if self.kind == "postgres" else json.dumps(v)

    def execute(self, sql: str, params: Iterable[Any] = ()) -> None:
        with _LOCK:
            self.c.execute(self._sql(sql), tuple(params))
            if self.kind == "sqlite":
                self.c.commit()

    def rows(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with _LOCK:
            cur = self.c.execute(self._sql(sql), tuple(params))
            out = [dict(r) for r in cur.fetchall()]
        for r in out:
            v = r.get("vec")
            if isinstance(v, str):
                try:
                    r["vec"] = json.loads(v) if v.startswith("[") else []
                except ValueError:
                    r["vec"] = []
            elif v is not None and not isinstance(v, list):
                r["vec"] = [float(x) for x in v]
            g = r.get("acl_groups")
            if isinstance(g, str):
                r["acl_groups"] = json.loads(g or "[]")
        return out


def db() -> DB:
    from backend.core import store

    key = f"{dsn()}|{store.STATE_DIR}"
    with _LOCK:
        if key not in _DB:
            _DB[key] = DB()
        return _DB[key]


def reset() -> None:
    with _LOCK:
        _DB.clear()


def embed(text: str) -> list[float]:
    from backend.aios import index

    return index.embed(text)


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    return sum(x * y for x, y in zip(a, b)) / ((math.sqrt(sum(x * x for x in a)) or 1.0) * (math.sqrt(sum(y * y for y in b)) or 1.0))
