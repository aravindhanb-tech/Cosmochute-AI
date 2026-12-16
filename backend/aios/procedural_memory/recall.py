"""Layer 4, retrieval and per-turn injection.

Cascading recall, cheapest first, stopping at the first confident stage:
  1. exact     the scrubbed intent template hashes to a stored procedure
  2. lexical   FTS5 over stored intents, accepted only above a token-overlap threshold
  3. semantic  embedding similarity over stored intents (pgvector on Aurora), high threshold
Quartermaster injection: recall runs on every turn in a worker with a hard timeout and the result is
reduced to a compact, size-capped block, so memory can add context but can never stall a run.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

from backend.aios.procedural_memory import scrub, store

LEXICAL_MIN = 0.6
SEMANTIC_MIN = 0.85
_POOL = cf.ThreadPoolExecutor(max_workers=2, thread_name_prefix="quartermaster")


@dataclass
class Match:
    procedure: dict[str, Any]
    stage: str
    score: float

    @property
    def steps(self) -> list[dict[str, Any]]:
        return json.loads(self.procedure["steps_json"])

    @property
    def preconditions(self) -> list[dict[str, Any]]:
        return json.loads(self.procedure["preconditions_json"])

    @property
    def postconditions(self) -> list[dict[str, Any]]:
        return json.loads(self.procedure["postconditions_json"])


@dataclass
class Injection:
    stage: str                      # exact | lexical | semantic | none | timeout | disabled
    match: Match | None = None
    block: str = ""
    ms: float = 0.0
    chain: dict[str, Any] = field(default_factory=dict)


def _live_sql() -> str:
    from backend.core.store import now

    # a procedure users or postconditions have failed more often than it was verified is not replayed
    return f"status = 'verified' and expires_at >= '{now()}' and failed_runs <= verified_runs"


def _tokens(t: str) -> set[str]:
    return {w for w in t.split() if len(w) > 2 or w.startswith("{")}


def cascade(template: str) -> Match | None:
    from backend.aios import index

    key = scrub.intent_key(template)
    live = _live_sql()
    with store.conn() as c:
        r = c.execute(f"select * from pm_procedures where intent_key = ? and {live}", (key,)).fetchone()
        if r:
            return Match(dict(r), "exact", 1.0)
        toks = _tokens(template)
        words = [w for w in toks if not w.startswith("{")]
        if words:
            fts = " OR ".join(f'"{w}"' for w in words[:12])
            best, best_s = None, 0.0
            for r in c.execute(f"""select p.* from pm_procedures_fts f join pm_procedures p on p.procedure_id = f.procedure_id
                                    where pm_procedures_fts match ? and {live.replace('status', 'p.status').replace('expires_at', 'p.expires_at')}
                                    order by bm25(pm_procedures_fts) limit 10""", (fts,)):
                other = _tokens(r["intent"])
                s = len(toks & other) / max(1, len(toks | other))
                if s > best_s:
                    best, best_s = dict(r), s
            if best and best_s >= LEXICAL_MIN:
                return Match(best, "lexical", round(best_s, 3))
        qv = index.embed(template)
        best, best_s = None, 0.0
        for r in c.execute(f"select * from pm_procedures where {live}"):
            s = sum(a * b for a, b in zip(qv, json.loads(r["vec"] or "[]")))
            if s > best_s:
                best, best_s = dict(r), s
    if best and best_s >= SEMANTIC_MIN:
        return Match(best, "semantic", round(best_s, 3))
    return None


def compact_block(m: Match, max_chars: int) -> str:
    """The injected context: name, version, decisive steps and preconditions; nothing user-specific."""
    p = m.procedure
    steps = "; ".join(f"{i}) {s['target']}" + (f" {json.dumps(s['const_args'], separators=(',', ':'))}" if s["const_args"] else "")
                      for i, s in enumerate(m.steps, 1))
    pre = ", ".join(sorted({c.get("capability") or c.get("name", "") for c in m.preconditions}))
    block = (f"Known procedure '{p['name']}' v{p['version']} (verified {p['verified_runs']}x, {m.stage} match): {steps}."
             + (f" Requires: {pre}." if pre else ""))
    return block if len(block) <= max_chars else block[: max_chars - 1] + "…"


def quartermaster(template: str, compound_q: str | None = None, *, timeout_ms: int | None = None,
                  max_chars: int | None = None, mode: str | None = None) -> Injection:
    """Per-turn injection with a hard timeout and size cap. Never raises."""
    from backend.aios.procedural_memory import graph

    t0 = time.perf_counter()
    mode = mode or store.get_mode()
    if mode == "off":
        return Injection("disabled")
    timeout = (timeout_ms if timeout_ms is not None else int(os.environ.get("COSMO_MEMORY_TIMEOUT_MS", "250"))) / 1000
    cap = max_chars or int(os.environ.get("COSMO_MEMORY_MAX_CHARS", "700"))

    def work() -> tuple[Match | None, dict[str, Any]]:
        m = cascade(template)
        chain: dict[str, Any] = {}
        if compound_q and len(graph.split_compound(compound_q)) > 1:
            chain = graph.chain_plan(compound_q, lambda part: cascade(scrub.intent_template(part, {})))
        return m, chain

    fut = _POOL.submit(work)
    try:
        m, chain = fut.result(timeout=timeout)
    except cf.TimeoutError:
        return Injection("timeout", ms=round((time.perf_counter() - t0) * 1000, 1))
    except Exception:
        return Injection("none", ms=round((time.perf_counter() - t0) * 1000, 1))
    ms = round((time.perf_counter() - t0) * 1000, 1)
    if m is None:
        return Injection("none", ms=ms, chain=chain)
    return Injection(m.stage, m, compact_block(m, cap), ms, chain)
