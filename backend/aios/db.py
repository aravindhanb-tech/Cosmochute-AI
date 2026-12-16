"""AIOS tables. SQLite locally; the same shapes are in infra/aws/schema_aurora_pgvector.sql for Aurora."""

from __future__ import annotations

import sqlite3
import threading

from backend.core.store import get_db

LOCK = threading.RLock()

AIOS_SCHEMA = """
create table if not exists aios_objects (
  obj_id text primary key,
  obj_type text not null,           -- Requirement | SpecDocument | PullRequest | ChangeRequest | Decision | Issue
  source text not null,             -- waypoint | sharepoint | github | teams | cosmo
  external_ref text not null,
  title text not null default '',
  status text not null default '',
  revision text not null default '',
  content_hash text not null default '',
  data_class text not null default 'general',
  url text not null default '',
  acl text not null default '[]',   -- JSON principal ids mirrored from the source tool; [] = nobody
  attrs_json text not null default '{}',
  updated_at text not null
);
create index if not exists ix_aios_objects_type on aios_objects(obj_type);

create table if not exists aios_links (
  src text not null,
  dst text not null,
  rel text not null,                -- implements | references | specifies | changes | decides | fixes
  evidence text not null default '',
  source text not null default '',
  created_at text not null,
  primary key (src, dst, rel)
);
create index if not exists ix_aios_links_dst on aios_links(dst);

create table if not exists aios_chunks (
  chunk_id text primary key,
  source text not null,             -- sharepoint | waypoint
  source_ref text not null,         -- m365:<drive>:<item> | waypoint:<project>:<req>
  doc_id text not null,
  title text not null,
  revision text not null,
  release_status text not null,     -- released | draft | unknown
  data_class text not null,
  acl text not null,                -- JSON principal ids mirrored from the source (user:/group:/upn:/tenant:)
  acl_source text not null,         -- graph_permissions | reader_only | waypoint_members | none
  section text not null default '',
  text text not null,
  url text not null default '',
  vec text not null default '',     -- JSON float array (pgvector in Aurora)
  content_hash text not null,
  indexed_at text not null
);
create index if not exists ix_aios_chunks_ref on aios_chunks(source_ref);
create virtual table if not exists aios_chunks_fts using fts5(chunk_id unindexed, title, section, text);

create table if not exists aios_approvals (
  approval_id text primary key,
  tool text not null,
  actor_id text not null,
  principal_oid text not null,
  params_json text not null,
  preview_json text not null,
  diff_hash text not null,
  idem_key text not null unique,
  status text not null,             -- staged | inspected | committed | rejected | expired | failed
  inspected_at text,
  inspected_hash text,
  approved_at text,
  result_json text,
  created_at text not null,
  expires_at real not null
);

create table if not exists aios_drafts (
  draft_id text primary key,
  tool text not null,
  actor_id text not null,
  sandbox text not null,
  payload_json text not null,
  result_json text not null,
  created_at text not null
);

create table if not exists aios_change_events (   -- digital thread: a change in one tool, items affected in others
  event_id text primary key,
  at text not null,
  obj_id text not null,
  obj_type text not null,
  source text not null,
  title text not null default '',
  change text not null,             -- updated | status:<old>-><new> | revision:<old>-><new>
  impacted_json text not null,      -- [obj_id, ...] linked objects (filtered per caller at read time)
  acl text not null default '[]'    -- the changed object's source ACL
);
create index if not exists ix_aios_change_at on aios_change_events(at);

create table if not exists aios_skills (
  skill_id text primary key,
  name text not null,
  trigger text not null,
  steps_json text not null,
  owner text not null,
  owner_oid text not null,
  expires_at text not null,
  verified_runs integer not null default 0,
  failed_runs integer not null default 0,
  status text not null default 'candidate',   -- candidate | verified | retired
  created_at text not null,
  updated_at text not null
);
"""


_CHUNK_COLUMNS = {
    "section_path": "text not null default '[]'",   # JSON list: [document title, parent heading, ..., heading]
    "kind": "text not null default 'text'",          # text | table
    "chunk_seq": "integer not null default 0",
    "words": "integer not null default 0",
}


def conn() -> sqlite3.Connection:
    c = get_db()
    # v1 used role tags; v2 mirrors source ACLs. Drop pre-v2 AIOS tables (derived data, rebuilt by sync).
    cols = {r["name"] for r in c.execute("pragma table_info(aios_chunks)").fetchall()}
    if cols and "acl" not in cols:
        c.executescript("drop table if exists aios_chunks; drop table if exists aios_chunks_fts; "
                        "drop table if exists aios_objects; drop table if exists aios_approvals; drop table if exists aios_skills;")
    c.executescript(AIOS_SCHEMA)
    have = {r["name"] for r in c.execute("pragma table_info(aios_chunks)").fetchall()}
    for col, ddl in _CHUNK_COLUMNS.items():   # additive migration: chunker metadata
        if col not in have:
            c.execute(f"alter table aios_chunks add column {col} {ddl}")
    return c
