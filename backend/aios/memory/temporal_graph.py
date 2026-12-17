"""Layer 4: bi-temporal knowledge graph for Connected Context and Living Memory (Graphiti model).

Every fact is an edge  subject --predicate--> object  with two time axes:
  valid time        valid_from / invalid_at   when the fact was true in the world
  transaction time  created_at / expired_at   when Cosmo learned it / stopped believing it
and a link to the episode (source event) that asserted it. A newer fact about the same subject + predicate closes the
older one (invalid_at = new valid_from, expired_at = now): nothing is deleted, so "what did we believe on date X" works.

Retrieval is hybrid: full-text (SQLite FTS5 / Postgres tsvector) + vector (the memory store's embeddings) + graph
(facts around the entities the query names), fused with reciprocal-rank fusion.

Backends
  local     tables in the memory store: SQLite file locally (zero services), Aurora PostgreSQL + pgvector when
            COSMO_MEMORY_DSN is set (production)
  graphiti  graphiti-core on Neo4j / FalkorDB / Amazon Neptune when COSMO_GRAPH_URI is set (see GraphitiGraph)

Procedural memory (pm_* tables, .claude/skills) is a separate store and is never read or written here.
Episodes keep a reference and a content hash only, never raw document text.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable

from backend.aios.memory import store

log = logging.getLogger("cosmo.memory.graph")

_SQLITE = """
create table if not exists tg_episodes (episode_id text primary key, owner text not null, source text not null,
  ref text not null default '', content_sha text not null default '', created_at text not null);
create table if not exists tg_entities (entity_id text primary key, owner text not null, name text not null,
  kind text not null default 'thing', created_at text not null);
create unique index if not exists ux_tg_entity on tg_entities(owner, name);
create table if not exists tg_facts (fact_id text primary key, owner text not null, subject_id text not null,
  predicate text not null, object_id text, value text not null default '', fact text not null,
  valid_from text not null, invalid_at text, created_at text not null, expired_at text, episode_id text,
  data_class text not null default 'internal', vec text);
create index if not exists ix_tg_live on tg_facts(owner, subject_id, predicate, invalid_at);
create virtual table if not exists tg_fts using fts5(fact_id unindexed, owner unindexed, fact);
"""
_PG = """
create table if not exists tg_episodes (episode_id text primary key, owner text not null, source text not null,
  ref text not null default '', content_sha text not null default '', created_at timestamptz not null);
create table if not exists tg_entities (entity_id text primary key, owner text not null, name text not null,
  kind text not null default 'thing', created_at timestamptz not null, unique (owner, name));
create table if not exists tg_facts (fact_id text primary key, owner text not null, subject_id text not null,
  predicate text not null, object_id text, value text not null default '', fact text not null,
  valid_from timestamptz not null, invalid_at timestamptz, created_at timestamptz not null, expired_at timestamptz,
  episode_id text, data_class text not null default 'internal', vec vector(256));
create index if not exists ix_tg_live on tg_facts(owner, subject_id, predicate) where invalid_at is null;
create index if not exists ix_tg_fts on tg_facts using gin (to_tsvector('simple', fact));
"""
_READY: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _iso(v: Any) -> str:
    if v is None or v == "":
        return _now()
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat(timespec="microseconds")
    return str(v)


def _db() -> Any:
    d = store.db()
    key = f"{d.kind}:{id(d)}"
    if key not in _READY:
        if d.kind == "postgres":
            d.c.execute(_PG)
        else:
            d.c.executescript(_SQLITE)
        _READY.add(key)
    return d


class LocalGraph:
    name = "local"

    # ------------------------------------------------------------ writes
    def add_episode(self, owner: str, source: str, ref: str = "", content: str = "") -> str:
        eid = "EP-" + uuid.uuid4().hex[:16]
        sha = hashlib.sha256(content.encode()).hexdigest()[:24] if content else ""
        _db().execute("insert into tg_episodes values (?,?,?,?,?,?)", (eid, owner, source, ref[:300], sha, _now()))
        return eid

    def _entity(self, owner: str, name: str, kind: str = "thing") -> str:
        d = _db()
        row = d.rows("select entity_id from tg_entities where owner = ? and name = ?", (owner, name))
        if row:
            return row[0]["entity_id"]
        eid = "EN-" + uuid.uuid4().hex[:16]
        d.execute("insert into tg_entities values (?,?,?,?,?)", (eid, owner, name[:200], kind, _now()))
        return eid

    def assert_fact(self, owner: str, subject: str, predicate: str, value: str, *, valid_from: Any = None,
                    episode_id: str = "", data_class: str = "internal", object_entity: bool = False,
                    subject_kind: str = "thing") -> dict[str, Any]:
        """Add a fact; an open fact with the same subject + predicate and a different value is invalidated, not deleted."""
        from backend.aios import observability as obs

        with obs.span("memory.graph.assert", obs.CHAIN, graph__backend=self.name, graph__predicate=predicate):
            d = _db()
            vf = _iso(valid_from)
            sid = self._entity(owner, subject, subject_kind)
            oid = self._entity(owner, value) if object_entity else None
            live = d.rows("select * from tg_facts where owner = ? and subject_id = ? and predicate = ? and invalid_at is null",
                          (owner, sid, predicate))
            same = [r for r in live if _norm(r["value"]) == _norm(value)]
            if same:
                return {"outcome": "reinforced", "fact_id": same[0]["fact_id"], "invalidated": []}
            text = f"{subject} {predicate.replace('_', ' ')} {value}"
            fid = "FA-" + uuid.uuid4().hex[:16]
            now = _now()
            d.execute("insert into tg_facts (fact_id, owner, subject_id, predicate, object_id, value, fact, valid_from, invalid_at, "
                      "created_at, expired_at, episode_id, data_class, vec) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (fid, owner, sid, predicate, oid, value[:300], text[:400], vf, None, now, None, episode_id or None,
                       data_class, d.vec_param(store.embed(text))))
            if d.kind == "sqlite":
                d.execute("insert into tg_fts (fact_id, owner, fact) values (?,?,?)", (fid, owner, text[:400]))
            closed = []
            for r in live:                                  # bi-temporal invalidation
                d.execute("update tg_facts set invalid_at = ?, expired_at = ? where fact_id = ?", (vf, now, r["fact_id"]))
                closed.append(r["fact_id"])
            return {"outcome": "superseded" if closed else "added", "fact_id": fid, "invalidated": closed}

    # ------------------------------------------------------------ reads
    def facts(self, owner: str, subject: str | None = None, *, include_invalid: bool = False) -> list[dict[str, Any]]:
        d = _db()
        sql = ("select f.*, s.name as subject from tg_facts f join tg_entities s on s.entity_id = f.subject_id where f.owner = ?"
               + (" and s.name = ?" if subject else "") + ("" if include_invalid else " and f.invalid_at is null")
               + " order by f.valid_from")
        return [_clean(r) for r in d.rows(sql, (owner, subject) if subject else (owner,))]

    def as_of(self, owner: str, when: Any, subject: str | None = None) -> list[dict[str, Any]]:
        """What was true at `when` (valid time)."""
        t = _iso(when)
        return [r for r in self.facts(owner, subject, include_invalid=True)
                if str(r["valid_from"]) <= t and (r["invalid_at"] is None or str(r["invalid_at"]) > t)]

    def search(self, owners: Iterable[str], query: str, *, k: int = 6, at: Any = None) -> list[dict[str, Any]]:
        """Hybrid retrieval over current (or as-of) facts: full-text + vector + graph, reciprocal-rank fused."""
        from backend.aios import observability as obs

        owners = [o for o in owners if o]
        if not owners:
            return []
        with obs.span("memory.graph.search", obs.RETRIEVER, graph__backend=self.name):
            d = _db()
            marks = ",".join("?" for _ in owners)
            pool = [_clean(r) for r in d.rows(
                f"select f.*, s.name as subject from tg_facts f join tg_entities s on s.entity_id = f.subject_id "
                f"where f.owner in ({marks}) order by f.created_at desc limit 800", owners)]
            if at is None:
                pool = [r for r in pool if r["invalid_at"] is None]
            else:
                t = _iso(at)
                pool = [r for r in pool if str(r["valid_from"]) <= t and (r["invalid_at"] is None or str(r["invalid_at"]) > t)]
            ids = {r["fact_id"] for r in pool}
            ranked: list[list[str]] = []
            ranked.append([f for f in self._fulltext(d, owners, query) if f in ids])
            qv = store.embed(query)
            ranked.append([r["fact_id"] for r in sorted(pool, key=lambda r: -store.cosine(qv, _vec(r.get("vec"))))][:50])
            words = {w for w in re.findall(r"[a-z0-9][a-z0-9\-_.:]+", query.lower()) if len(w) > 2}
            hit_subjects = {r["subject_id"] for r in pool if words & set(re.findall(r"[a-z0-9][a-z0-9\-_.:]+", r["subject"].lower()))}
            ranked.append([r["fact_id"] for r in pool if r["subject_id"] in hit_subjects or (r.get("object_id") in hit_subjects)])
            score: dict[str, float] = {}
            for lst in ranked:
                for i, fid in enumerate(lst):
                    score[fid] = score.get(fid, 0.0) + 1.0 / (60 + i)
            by = {r["fact_id"]: r for r in pool}
            out = [dict(by[f], score=round(s, 5)) for f, s in sorted(score.items(), key=lambda kv: -kv[1]) if f in by][:k]
            for r in out:
                r.pop("vec", None)
            return out

    def _fulltext(self, d: Any, owners: list[str], query: str) -> list[str]:
        terms = [w for w in re.findall(r"[A-Za-z0-9]+", query) if len(w) > 2][:8]
        if not terms:
            return []
        marks = ",".join("?" for _ in owners)
        try:
            if d.kind == "postgres":
                rows = d.rows(f"select fact_id from tg_facts where owner in ({marks}) and to_tsvector('simple', fact) @@ "
                              f"plainto_tsquery('simple', ?) limit 50", (*owners, " ".join(terms)))
            else:
                q = " OR ".join(f'"{t}"' for t in terms)
                rows = d.rows(f"select fact_id from tg_fts where tg_fts match ? and owner in ({marks}) order by rank limit 50",
                              (q, *owners))
            return [r["fact_id"] for r in rows]
        except Exception as e:                           # full-text is one signal of three; never fail retrieval on it
            log.warning("full-text search unavailable: %s", type(e).__name__)
            return []

    def episode(self, episode_id: str) -> dict[str, Any] | None:
        r = _db().rows("select * from tg_episodes where episode_id = ?", (episode_id,))
        return dict(r[0]) if r else None


def _norm(v: str) -> str:
    return re.sub(r"\s+", " ", str(v or "").strip().lower())


def _vec(v: Any) -> list[float]:
    if isinstance(v, list):
        return v
    try:
        return json.loads(v) if isinstance(v, str) else list(v or [])
    except Exception:
        return []


def _clean(r: Any) -> dict[str, Any]:
    out = dict(r)
    for k in ("valid_from", "invalid_at", "created_at", "expired_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat(timespec="microseconds")
    return out


class GraphitiGraph(LocalGraph):
    """graphiti-core on Neo4j / FalkorDB / Neptune (COSMO_GRAPH_URI). Facts are written as Graphiti EntityEdges with their
    valid_at / invalid_at set by us (structured facts, so no LLM extraction is needed); embeddings use the memory
    store's local embedder. Reads use the same local store mirror, so retrieval behaves identically in tests."""

    name = "graphiti"

    def __init__(self, uri: str):
        self.uri = uri
        self.driver = _graphiti_driver(uri)

    def assert_fact(self, owner: str, subject: str, predicate: str, value: str, **kw: Any) -> dict[str, Any]:
        out = super().assert_fact(owner, subject, predicate, value, **kw)
        try:
            _mirror_to_graphiti(self.driver, owner, subject, predicate, value, out, kw.get("valid_from"))
        except Exception as e:                          # the local record already holds the fact
            log.warning("graphiti write failed: %s", type(e).__name__)
        return out


def _graphiti_driver(uri: str) -> Any:
    if uri.startswith(("bolt://", "neo4j://", "neo4j+s://")):
        from graphiti_core.driver.neo4j_driver import Neo4jDriver

        return Neo4jDriver(uri, os.getenv("COSMO_GRAPH_USER", "neo4j"), os.getenv("COSMO_GRAPH_PASSWORD", ""))
    if uri.startswith(("falkor://", "redis://")):
        from graphiti_core.driver.falkordb_driver import FalkorDriver

        host, _, port = uri.split("://", 1)[1].partition(":")
        return FalkorDriver(host=host, port=int(port or 6379))
    if uri.startswith("neptune"):
        from graphiti_core.driver.neptune_driver import NeptuneDriver

        return NeptuneDriver(host=uri, aoss_host=os.getenv("COSMO_GRAPH_AOSS_HOST", ""))
    raise ValueError("COSMO_GRAPH_URI must be bolt://, neo4j://, falkor:// or neptune-db://")


def _mirror_to_graphiti(driver: Any, owner: str, subject: str, predicate: str, value: str, out: dict[str, Any], valid_from: Any) -> None:
    import asyncio

    from graphiti_core.edges import EntityEdge
    from graphiti_core.nodes import EntityNode

    async def go() -> None:
        now = datetime.now(timezone.utc)
        vf = datetime.fromisoformat(_iso(valid_from))
        s = EntityNode(name=subject, group_id=owner, labels=["Entity"], created_at=now)
        o = EntityNode(name=value[:200], group_id=owner, labels=["Entity"], created_at=now)
        s.name_embedding, o.name_embedding = store.embed(subject), store.embed(value)
        await s.save(driver)
        await o.save(driver)
        fact = f"{subject} {predicate.replace('_', ' ')} {value}"
        e = EntityEdge(uuid=out["fact_id"], source_node_uuid=s.uuid, target_node_uuid=o.uuid, name=predicate, fact=fact,
                       group_id=owner, created_at=now, valid_at=vf, episodes=[], fact_embedding=store.embed(fact))
        await e.save(driver)
        for old in out.get("invalidated") or []:
            prev = await EntityEdge.get_by_uuid(driver, old)
            prev.invalid_at, prev.expired_at = vf, now
            await prev.save(driver)

    asyncio.run(go())


_GRAPH: dict[str, Any] = {}


def graph() -> LocalGraph:
    uri = os.getenv("COSMO_GRAPH_URI", "").strip()
    key = uri or "local"
    if key not in _GRAPH:
        try:
            _GRAPH[key] = GraphitiGraph(uri) if uri else LocalGraph()
        except Exception as e:                           # no graph DB reachable: the embedded store keeps working
            log.warning("graph backend unavailable (%s); using the local store", type(e).__name__)
            _GRAPH[key] = LocalGraph()
    return _GRAPH[key]


def reset() -> None:
    _GRAPH.clear()
    _READY.clear()
