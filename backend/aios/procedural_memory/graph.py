"""Layer 3, graph assembly: procedures that share steps become a graph.

  * shares_prefix  A's step targets are a strict prefix of B's: B extends A, and A is reusable inside B
  * uses_subskill  a run of >= 1 step targets shared by >= 2 procedures becomes a named sub-skill
Compound requests ("check my PRs and then who mentioned me") are planned by chaining procedures part by
part; any part no verified procedure covers is returned as an explicit gap where the planner (or the
model) has to reason instead of replaying.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable

from backend.aios.procedural_memory import store

_SPLIT = re.compile(r"\s*(?:;|\band then\b|\bthen\b|\bafter that\b|\balso\b|,\s*and\b|\band\b(?=\s+(?:what|who|which|show|list|"
                    r"check|find|summari[sz]e|draft|open|tell|give|any)\b))\s*", re.I)


def _targets(p: dict[str, Any]) -> list[str]:
    return [s["target"] for s in json.loads(p["steps_json"])]


def rebuild() -> dict[str, int]:
    from backend.core.store import now

    procs = store.rows("select procedure_id, steps_json from pm_procedures where status = 'verified'")
    seqs = {p["procedure_id"]: _targets(p) for p in procs}
    edges: set[tuple[str, str, str, str]] = set()
    shared: dict[tuple[str, ...], set[str]] = {}
    ids = list(seqs)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            sa, sb = seqs[a], seqs[b]
            short, long_, s_id, l_id = (sa, sb, a, b) if len(sa) <= len(sb) else (sb, sa, b, a)
            if len(short) < len(long_) and long_[:len(short)] == short:
                edges.add((s_id, l_id, "shares_prefix", " > ".join(short)))
            # every common contiguous run of targets
            for n in range(1, len(short) + 1):
                for k in range(len(short) - n + 1):
                    run = tuple(short[k:k + n])
                    if any(tuple(long_[j:j + n]) == run for j in range(len(long_) - n + 1)):
                        shared.setdefault(run, set()).update({a, b})
    # keep maximal runs only (drop a run contained in a longer shared run used by the same procedures)
    maximal = {r: u for r, u in shared.items()
               if not any(len(o) > len(r) and u <= ou and any(o[j:j + len(r)] == r for j in range(len(o) - len(r) + 1))
                          for o, ou in shared.items())}
    ts = now()
    with store.LOCK, store.conn() as c:
        c.execute("delete from pm_edges")
        c.execute("delete from pm_subskills")
        for src, dst, rel, detail in edges:
            c.execute("insert or ignore into pm_edges (src, dst, rel, detail) values (?,?,?,?)", (src, dst, rel, detail))
        for run, users in maximal.items():
            sid = "sub_" + hashlib.sha256("|".join(run).encode()).hexdigest()[:12]
            c.execute("insert or replace into pm_subskills (subskill_id, targets_json, used_by, updated_at) values (?,?,?,?)",
                      (sid, json.dumps(list(run)), len(users), ts))
            for u in users:
                c.execute("insert or ignore into pm_edges (src, dst, rel, detail) values (?,?,?,?)", (u, sid, "uses_subskill", " > ".join(run)))
        c.commit()
    return {"procedures": len(seqs), "edges": len(edges), "subskills": len(maximal)}


def split_compound(q: str) -> list[str]:
    parts = [p.strip(" ,.?") for p in _SPLIT.split(q or "") if p and p.strip(" ,.?")]
    return parts if len(parts) > 1 and all(len(p.split()) >= 2 for p in parts) else [q]


def chain_plan(q: str, recall_part: Callable[[str], Any]) -> dict[str, Any]:
    """Plan a compound request by chaining procedures; uncovered parts are named gaps."""
    parts = split_compound(q)
    plan: dict[str, Any] = {"parts": [], "gaps": []}
    for part in parts:
        m = recall_part(part)
        if m is not None:
            plan["parts"].append({"part": part, "procedure_id": m.procedure["procedure_id"], "stage": m.stage})
        else:
            plan["parts"].append({"part": part, "procedure_id": None, "stage": "none"})
            plan["gaps"].append({"part": part, "reason": "no verified procedure covers this part; the planner reasons here"})
    return plan


def snapshot() -> dict[str, Any]:
    return {"procedures": store.rows("select procedure_id, name, version, status, verified_runs, failed_runs, expires_at "
                                     "from pm_procedures order by updated_at desc limit 50"),
            "edges": store.rows("select * from pm_edges limit 200"),
            "subskills": store.rows("select * from pm_subskills order by used_by desc limit 50")}
