"""Hybrid retrieval: pre-retrieval ACL + release filter -> BM25 and dense lists -> Reciprocal Rank Fusion
-> two-stage rerank -> optional live access re-check.

  1. Filter   SQL WHERE on the caller's principal ids (source-mirrored ACL) and release_status, applied
              before any scoring, so a chunk the caller may not read is never even a candidate.
  2. Recall   BM25 (FTS5) top-N, with exact identifiers (ICD-MECH-001, CR-302, REQ-...) searched as
              phrases; dense cosine top-N over the same filtered rows (pgvector `<=>` on Aurora).
  3. Fuse     RRF: score = sum 1 / (K + rank) over both lists; robust to the two scales differing.
  4. Rerank 1 cheap features over the fused pool: exact-ID hit, query-term coverage, heading match.
  5. Rerank 2 passage-level: best sentence and term proximity (the span that covers most query terms);
              a Bedrock rerank model can replace this stage for general-class data (COSMO_RERANK_MODEL).
  6. Diversity at most PER_DOC chunks per document, so multi-document questions see several sources.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

RRF_K = 60
POOL = 50
STAGE1_KEEP = 24
PER_DOC = 2
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.\-]{1,}")
ID_RX = re.compile(r"\b[A-Z]{2,8}(?:-[A-Z0-9]{1,10}){1,4}\b")
_SENT = re.compile(r"(?<=[.!?;])\s+|\n+")
_ROW = re.compile(r"^[A-Za-z0-9][\w./ -]{0,40}: [^\n]*; [^\n]*$")
_STOP = set("""the a an and or of to in on for with by is are was were be been what which who how when where why does do did
this that these those it its as at from about into than then there their our your my me i we you they shall should can could
would will may might must not no yes any all each per vs versus tell give show list find""".split())


@dataclass
class Hit:
    chunk: dict[str, Any]
    rrf: float = 0.0
    bm_rank: int | None = None
    vec_rank: int | None = None
    stage1: float = 0.0
    score: float = 0.0
    best_sentence: str = ""
    features: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {**self.chunk, "score": round(self.score, 4), "rrf": round(self.rrf, 5), "bm_rank": self.bm_rank,
                "vec_rank": self.vec_rank, "best_sentence": self.best_sentence, "features": self.features}


def query_terms(q: str) -> list[str]:
    return [t for t in dict.fromkeys(_TOKEN.findall((q or "").lower())) if len(t) > 2 and t not in _STOP][:16]


def query_ids(q: str) -> list[str]:
    return list(dict.fromkeys(m.upper() for m in ID_RX.findall(q or "")))


def _fts_query(terms: list[str], ids: list[str]) -> str:
    parts = [f'"{" ".join(re.split(r"[-_.]", i.lower()))}"' for i in ids]      # phrase match for IDs
    parts += [f'"{t}"' for t in terms if not any(t in i.lower() for i in ids)]
    return " OR ".join(parts)


def _filters(principal_ids: list[str], include_unreleased: bool, sources: list[str] | None) -> tuple[str, list[Any]]:
    where = ["exists (select 1 from json_each(c.acl) j where j.value in (%s))" % ",".join("?" * len(principal_ids))]
    args: list[Any] = list(principal_ids)
    if not include_unreleased:
        where.append("c.release_status = 'released'")
    if sources:
        where.append("c.source in (%s)" % ",".join("?" * len(sources)))
        args += sources
    return " and ".join(where), args


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _coverage(terms: list[str], text: str) -> float:
    if not terms:
        return 0.0
    low = text.lower()
    return sum(1 for t in terms if t in low) / len(terms)


def _best_span(terms: list[str], text: str) -> tuple[str, float]:
    """The sentence (or two adjacent) covering most query terms, and a proximity score in [0, 1]."""
    units: list[str] = []
    for line in (text or "").split("\n"):
        line = line.strip()
        if not line:
            continue
        if _ROW.match(line):              # a table row is quoted whole, never cut into cells
            units.append(line)
        else:
            units += [u.strip() for u in _SENT.split(line) if u.strip()]
    keep = [(i, u) for i, u in enumerate(units) if len(u) > 20 or _ROW.match(u)]
    if not keep:
        return text[:300], _coverage(terms, text)
    best, best_s = keep[0][1], -1.0
    for j, (i, s) in enumerate(keep):
        cands = [s]
        if j + 1 < len(keep) and keep[j + 1][0] == i + 1 and not _ROW.match(s):   # only truly adjacent sentences
            cands.append(f"{s} {keep[j + 1][1]}")
        for cand in cands:
            cov = _coverage(terms, cand)
            score = cov - 0.002 * max(0, len(cand) - 300)     # prefer tight spans
            if score > best_s:
                best, best_s = cand, score
    return best[:400], max(0.0, min(1.0, best_s))


def hybrid(query: str, principal_ids: Iterable[str], *, k: int = 6, sources: Iterable[str] | None = None,
           include_unreleased: bool = False, verify: Callable[[dict[str, Any]], bool] | None = None,
           embed: Callable[[str], list[float]] | None = None, conn_factory: Callable[[], Any] | None = None) -> list[Hit]:
    from backend.aios import index as index_mod
    from backend.aios.db import conn as default_conn

    ids = sorted(set(principal_ids))
    if not ids or not (query or "").strip():
        return []
    embed = embed or index_mod.embed
    conn_factory = conn_factory or default_conn
    terms, qids = query_terms(query), query_ids(query)
    where, args = _filters(ids, include_unreleased, list(sources) if sources else None)
    rows: dict[str, dict[str, Any]] = {}
    bm: list[str] = []
    with conn_factory() as c:
        fts = _fts_query(terms, qids)
        if fts:
            for r in c.execute(f"""select c.*, bm25(aios_chunks_fts, 0.0, 4.0, 2.0, 1.0) as bm from aios_chunks_fts f
                                   join aios_chunks c on c.chunk_id = f.chunk_id
                                   where aios_chunks_fts match ? and {where} order by bm limit {POOL}""", [fts, *args]):
                rows[r["chunk_id"]] = dict(r)
                bm.append(r["chunk_id"])
        # dense list over the same pre-filtered rows (Aurora: ORDER BY vec <=> :q LIMIT POOL with the same WHERE)
        qv = embed(query)
        dense: list[tuple[float, str]] = []
        for r in c.execute(f"select c.* from aios_chunks c where {where}", args):
            v = json.loads(r["vec"] or "[]")
            if v:
                dense.append((_cos(qv, v), r["chunk_id"]))
                rows.setdefault(r["chunk_id"], dict(r))
    dense.sort(reverse=True)
    vec = [cid for s, cid in dense[:POOL] if s > 0.05]
    fused: dict[str, Hit] = {}
    for rank, cid in enumerate(bm, 1):
        h = fused.setdefault(cid, Hit(rows[cid]))
        h.rrf += 1.0 / (RRF_K + rank)
        h.bm_rank = rank
    for rank, cid in enumerate(vec, 1):
        h = fused.setdefault(cid, Hit(rows[cid]))
        h.rrf += 1.0 / (RRF_K + rank)
        h.vec_rank = rank
    if not fused:
        return []
    # ---- stage 1: cheap features over the fused pool
    top_rrf = max(h.rrf for h in fused.values())
    for h in fused.values():
        ch = h.chunk
        body = f"{ch['title']} {ch.get('section', '')} {ch['text']}"
        id_hit = 1.0 if qids and any(i.lower() in body.lower() for i in qids) else 0.0
        cov = _coverage(terms, body)
        head = _coverage(terms, f"{ch['title']} {ch.get('section', '')}")
        h.features = {"rrf": round(h.rrf / top_rrf, 3), "id": id_hit, "coverage": round(cov, 3), "heading": round(head, 3)}
        h.stage1 = 0.35 * h.rrf / top_rrf + 0.35 * cov + 0.2 * head + 1.0 * id_hit
    pool = sorted(fused.values(), key=lambda h: -h.stage1)[:STAGE1_KEEP]
    # ---- stage 2: passage-level proximity (or a model reranker for general data)
    model_scores = _model_rerank(query, pool)
    for h in pool:
        h.best_sentence, prox = _best_span(terms, h.chunk["text"])
        h.features["proximity"] = round(prox, 3)
        h.score = model_scores[h.chunk["chunk_id"]] if model_scores else 0.5 * h.stage1 + 0.5 * prox + 0.6 * h.features["id"]
    ranked = sorted(pool, key=lambda h: -h.score)
    out: list[Hit] = []
    per_doc: dict[str, int] = {}
    checked: dict[str, bool] = {}
    for h in ranked:
        ref = h.chunk["source_ref"]
        if per_doc.get(ref, 0) >= PER_DOC:
            continue
        if verify is not None:
            ok = checked.setdefault(ref, bool(verify(h.chunk)))
            if not ok:
                continue
        per_doc[ref] = per_doc.get(ref, 0) + 1
        h.chunk.pop("vec", None)
        if isinstance(h.chunk.get("acl"), str):
            h.chunk["acl"] = json.loads(h.chunk["acl"])
        out.append(h)
        if len(out) >= k:
            break
    return out


def _model_rerank(query: str, pool: list[Hit]) -> dict[str, float] | None:
    """Optional Bedrock rerank for general-class chunks only (restricted text never leaves the host)."""
    model = os.environ.get("COSMO_RERANK_MODEL", "").strip()
    if not model or any(h.chunk.get("data_class", "general") != "general" for h in pool):
        return None
    try:
        from backend.aios import model_router

        if model_router.route("general").provider != "bedrock":
            return None
        import boto3  # type: ignore

        client = boto3.client("bedrock-agent-runtime")
        res = client.rerank(
            queries=[{"type": "TEXT", "textQuery": {"text": query}}],
            sources=[{"type": "INLINE", "inlineDocumentSource": {"type": "TEXT", "textDocument": {"text": h.chunk["text"][:4000]}}}
                     for h in pool],
            rerankingConfiguration={"type": "BEDROCK_RERANKING_MODEL", "bedrockRerankingConfiguration": {
                "numberOfResults": len(pool), "modelConfiguration": {"modelArn": model}}})
        return {pool[r["index"]].chunk["chunk_id"]: float(r["relevanceScore"]) for r in res.get("results", [])}
    except Exception:
        return None   # the local reranker is always the fallback


def confident(hits: list[Hit], query: str) -> bool:
    """Is the best passage actually about the question? (Refuse rather than cite something tangential.)"""
    if not hits:
        return False
    top = hits[0]
    if top.features.get("id"):
        return True
    terms = query_terms(query)
    need = 0.5 if len(terms) >= 3 else 0.67
    return top.features.get("coverage", 0) >= need and top.features.get("proximity", 0) >= min(need, 0.4)


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text or "") / 4)
