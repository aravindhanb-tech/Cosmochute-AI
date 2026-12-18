"""Living Memory: what a person (or a team) has told Cosmo about themselves and their work: preferences, writing
style, relationships, domain facts.

Each fact fills a slot (`subject_key`, e.g. "pref:answer_length"). A new value for the same slot supersedes the old
one (superseded_by + a 'supersedes' edge) instead of piling up; the same value again raises its confidence. Only
current facts are recalled. Personal items are visible to their owner only; team items to members of that Entra group.
This is declarative memory. Verified workflows live in procedural memory and are never written from here.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from backend.aios.memory import store

KINDS = ("preference", "style", "relationship", "fact", "domain")


def _now() -> str:
    from backend.core.store import now

    return now()


def _norm(v: str) -> str:
    return re.sub(r"\s+", " ", (v or "").strip().lower().rstrip(".!"))


def current(owner: str, subject_key: str) -> dict[str, Any] | None:
    rows = store.db().rows("select * from living_memory_items where owner_audit_id = ? and subject_key = ? and superseded_by is null "
                           "order by valid_from desc limit 1", (owner, subject_key))
    return rows[0] if rows else None


def upsert(owner: str, *, scope: str, kind: str, subject_key: str, statement: str, value: str, confidence: float = 0.6,
           source_turn: str = "") -> tuple[str, str]:
    """Write one fact. Returns (outcome, item_id): added | reinforced | superseded. Also mirrored into the bi-temporal
    graph (memory/temporal_graph.py), where the older value is invalidated with its time, never deleted."""
    out = _upsert(owner, scope=scope, kind=kind, subject_key=subject_key, statement=statement, value=value,
                  confidence=confidence, source_turn=source_turn)
    try:
        from backend.aios.memory import temporal_graph

        g = temporal_graph.graph()
        ep = g.add_episode(owner, "living_memory", ref=source_turn or out[1])
        g.assert_fact(owner, f"{scope}:{owner}", subject_key, value, episode_id=ep, subject_kind="person" if scope == "user" else "team")
    except Exception:                                    # the Living Memory row is the record; the graph is an index
        import logging

        logging.getLogger("cosmo.memory").exception("temporal graph mirror failed")
    return out


def _upsert(owner: str, *, scope: str, kind: str, subject_key: str, statement: str, value: str, confidence: float = 0.6,
            source_turn: str = "") -> tuple[str, str]:
    if scope not in ("user", "team") or kind not in KINDS or not owner or not subject_key:
        raise ValueError("invalid memory item")
    d, now = store.db(), _now()
    old = current(owner, subject_key)
    if old and _norm(old["value"]) == _norm(value):
        d.execute("update living_memory_items set evidence_count = evidence_count + 1, confidence = ?, updated_at = ? where item_id = ?",
                  (min(0.97, float(old["confidence"]) + 0.1), now, old["item_id"]))
        return "reinforced", old["item_id"]
    iid = "LM-" + uuid.uuid4().hex[:16]
    d.execute("insert into living_memory_items (item_id, scope, owner_audit_id, kind, subject_key, statement, value, confidence, "
              "valid_from, superseded_by, evidence_count, source_turn, vec, created_at, updated_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (iid, scope, owner, kind, subject_key, statement[:300], value[:200], confidence, now, None, 1, source_turn,
               d.vec_param(store.embed(f"{subject_key} {statement}")), now, now))
    if old:
        d.execute("update living_memory_items set superseded_by = ?, updated_at = ? where item_id = ?", (iid, now, old["item_id"]))
        d.execute("insert into living_memory_edges (src, dst, rel, created_at) values (?,?,?,?)", (iid, old["item_id"], "supersedes", now))
        return "superseded", iid
    return "added", iid


def _owners(principal: Any) -> list[str]:
    audit = getattr(principal, "audit_id", "") or ""
    return ([audit] if audit else []) + list(getattr(principal, "groups", ()) or ())


def recall(principal: Any, query: str = "", *, k: int = 6, kinds: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """Current facts this person may see: their own, plus their teams'. Never another person's."""
    owners = _owners(principal)
    if not owners:
        return []
    marks = ",".join("?" for _ in owners)
    rows = store.db().rows(f"select * from living_memory_items where superseded_by is null and owner_audit_id in ({marks}) "
                           "order by updated_at desc limit 400", owners)
    audit = getattr(principal, "audit_id", "")
    rows = [r for r in rows if (r["scope"] == "user" and r["owner_audit_id"] == audit) or
            (r["scope"] == "team" and r["owner_audit_id"] in set(getattr(principal, "groups", ()) or ()))]
    if kinds:
        rows = [r for r in rows if r["kind"] in kinds]
    qv = store.embed(query) if query else []
    for r in rows:
        r["score"] = round((store.cosine(qv, r.get("vec") or []) if qv else 0.0) + float(r["confidence"]) * 0.5
                           + (0.3 if r["kind"] in ("preference", "style") else 0.0), 4)
    rows.sort(key=lambda r: -r["score"])
    return [{k2: r[k2] for k2 in ("item_id", "scope", "kind", "subject_key", "statement", "value", "confidence", "valid_from")}
            for r in rows[:k]]


def history(principal: Any, subject_key: str) -> list[dict[str, Any]]:
    """Every version of one of this person's own facts, newest first."""
    audit = getattr(principal, "audit_id", "")
    return store.db().rows("select item_id, statement, value, valid_from, superseded_by, confidence from living_memory_items "
                           "where owner_audit_id = ? and scope = 'user' and subject_key = ? order by valid_from desc, created_at desc",
                           (audit, subject_key))


def remember_team(principal: Any, group_id: str, **item: Any) -> tuple[str, str]:
    """A team fact, written only by a member of that Entra group."""
    if group_id not in set(getattr(principal, "groups", ()) or ()):
        raise PermissionError("Only members of that team can add to its memory.")
    return upsert(group_id, scope="team", **item)


def preferences(principal: Any) -> dict[str, str]:
    """Current preferences as {slot: value}, for shaping answers."""
    return {r["subject_key"]: r["value"] for r in recall(principal, k=40, kinds=("preference", "style"))}
