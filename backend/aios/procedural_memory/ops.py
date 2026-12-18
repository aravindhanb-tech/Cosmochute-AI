"""Ops pattern: Match -> Replay -> Record, with fail-closed consent.

  Match    Quartermaster recall (recall.py) every turn, within a timeout and size cap.
  Replay   only if the consent mode allows it and every precondition holds against LIVE state (the caller's
           token scopes, connected tools). Steps run through the same gate as any other call, under the
           caller's own credentials: READ runs silently, DRAFT runs in its sandbox only when the user's own words
           asked for it, and every WRITE pauses as a staged approval (Inspect Diff, then Approve and Commit).
           Postconditions are verified afterwards.
  Record   mode 'on' only: the scrubbed trace is saved and, if verified, synthesised into a procedure. Every
           recall, helpful or not, gets a savings row (tool calls, tokens, time vs the no-memory baseline) and
           one audit line on the SHA-256 chain.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from backend.aios.procedural_memory import graph, recall, scrub, store, synth, targets
from backend.aios.procedural_memory.traces import TraceRecorder

_TIME_KEYS = {"days", "days_back", "days_ahead", "when", "start", "end"}


# ---------------------------------------------------------------- live-state checks

def _microsoft_caps(actor_id: str) -> dict[str, bool]:
    from backend.connectors import ms_oauth

    try:
        if not ms_oauth.is_connected(actor_id):
            return {}
        scopes = ms_oauth.token_scopes(actor_id).get("scopes")
        return ms_oauth.capabilities(scopes) if scopes is not None else {}
    except Exception:
        return {}


def _connector_ok(name: str, actor_id: str) -> bool:
    try:
        if name == "microsoft":
            from backend.connectors import ms_oauth

            return ms_oauth.is_connected(actor_id)
        if name == "github":
            from backend.connectors import github_actions

            return bool(github_actions.repo_permission())
        if name == "waypoint":
            from backend.aios import acl

            return bool(acl.waypoint_membership().get("ok"))
    except Exception:
        return False
    return False


def check_preconditions(m: recall.Match, actor_id: str) -> list[str]:
    """Unmet preconditions (empty list = may replay). Any check that errors counts as unmet (fail-closed)."""
    failures: list[str] = []
    caps: dict[str, bool] | None = None
    for p in m.preconditions:
        if p["kind"] == "microsoft_capability":
            caps = _microsoft_caps(actor_id) if caps is None else caps
            if not caps.get(p["capability"]):
                failures.append(f"needs {p['label']}")
        elif p["kind"] == "connector" and not _connector_ok(p["name"], actor_id):
            failures.append(f"{p['name']} not connected")
    return failures


# ---------------------------------------------------------------- replay plan

def _merge_args(st: dict[str, Any], base: dict[str, Any], explicit_window: bool) -> dict[str, Any]:
    args = dict(base)
    for k, v in st["const_args"].items():
        if explicit_window and k in _TIME_KEYS:
            continue          # the user's own time window wins over the remembered one
        args[k] = v
    return args


def _needs_input(tool: str, args: dict[str, Any]) -> bool:
    """A remembered step whose tool needs an input this turn doesn't supply (e.g. which meeting to open) can't
    be replayed: memory never fills in what the person didn't ask about."""
    try:
        from backend.aios import gate

        t = gate.REGISTRY.get(tool)
        req = (t.schema or {}).get("required") or [] if t else []
    except Exception:
        return False
    return any(k not in args for k in req) or bool(t and t.tier.value != "READ")


def replay_steps(m: recall.Match, planner_steps: list[Any], explicit_window: bool, step_cls: Any) -> tuple[list[Any], list[str], int]:
    """Merge a matched procedure into this turn's plan. Memory refines the plan, it never removes what was asked:
      * a planner step the procedure covers runs with the procedure's decisive constants (slot values still come
        from THIS question);
      * a planner step it doesn't cover runs as planned and is named as a gap (the planner reasons there);
      * procedure steps the planner didn't ask for are added only on an exact intent match.
    Returns (steps, gaps, number of steps taken from memory)."""
    resolved: list[tuple[str, dict[str, Any], str]] = []
    gaps: list[str] = []
    for st in m.steps:
        tool, how = targets.resolve(st)
        if tool is None:
            gaps.append(f"no tool currently does {st['target']}")
        else:
            resolved.append((tool, st, how))
    by_tool = {tool: (st, how) for tool, st, how in resolved}
    steps, used = [], 0
    for ps in planner_steps:
        hit = by_tool.pop(ps.tool, None)
        if hit is None:
            steps.append(ps)
            gaps.append(f"{targets.target_of(ps.tool)} isn't part of the remembered procedure; planned fresh")
            continue
        st, how = hit
        steps.append(step_cls(ps.tool, _merge_args(st, ps.args, explicit_window), f"known procedure ({how})"))
        used += 1
    if m.stage == "exact":
        for tool, (st, how) in by_tool.items():
            if st["slots"] or _needs_input(tool, st["const_args"]):
                gaps.append(f"{st['target']} needs details this question doesn't give")
                continue
            steps.append(step_cls(tool, _merge_args(st, {}, explicit_window), f"known procedure ({how})"))
            used += 1
    return steps, gaps, used


def postconditions(m: recall.Match, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    final = {c["target"]: c for c in calls}
    out = []
    for pc in m.postconditions:
        c = final.get(pc["target"])
        out.append({"target": pc["target"], "ok": bool(c and c["status"] == pc["expect_status"]),
                    "status": c["status"] if c else "not run"})
    return out


# ---------------------------------------------------------------- the per-turn session

@dataclass
class MemorySession:
    actor_id: str
    principal: Any
    q: str
    mode: str
    injection: recall.Injection
    recorder: TraceRecorder
    replayed: bool = False
    gaps: list[str] = field(default_factory=list)
    unmet: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        m = self.injection.match
        return {"mode": self.mode, "stage": self.injection.stage, "recall_ms": self.injection.ms,
                "procedure": {"id": m.procedure["procedure_id"], "name": m.procedure["name"], "version": m.procedure["version"]}
                if m else None, "replayed": self.replayed, "gaps": self.gaps, "unmet_preconditions": self.unmet,
                "injected": self.injection.block, "chain": self.injection.chain}


def begin(actor_id: str, principal: Any, q: str, planner_steps: list[Any]) -> MemorySession:
    slots: dict[str, str] = {}
    for s in planner_steps:
        slots.update(scrub.slot_values(s.args))
    template = scrub.intent_template(q, slots)
    mode = store.get_mode()
    inj = recall.quartermaster(template, q, mode=mode)
    rec = TraceRecorder(q=q, principal_audit_id=principal.audit_id)
    rec.slots.update(slots)
    return MemorySession(actor_id, principal, q, mode, inj, rec)


def plan_replay(sess: MemorySession, planner_steps: list[Any], explicit_window: bool, step_cls: Any) -> list[Any] | None:
    """Steps to replay instead of the planner's, or None (use the planner)."""
    m = sess.injection.match
    if m is None or sess.mode == "off":
        return None
    if not planner_steps and sess.injection.stage != "exact":
        return None     # only an exact match may act on a question the planner didn't recognise
    sess.unmet = check_preconditions(m, sess.actor_id)
    if sess.unmet:
        return None
    steps, gaps, used = replay_steps(m, planner_steps, explicit_window, step_cls)
    sess.gaps = gaps
    if not used:
        return None
    sess.replayed = True
    sess.recorder.memory_used = True
    sess.recorder.procedure_id = m.procedure["procedure_id"]
    return steps


def finish(sess: MemorySession, answer_rendered: bool, tokens: int = 0) -> dict[str, Any]:
    """Verify, record (mode 'on'), write the savings row and one audit line for this recall."""
    from backend.core.store import append_audit, now

    rec = sess.recorder
    rec.tokens = tokens + recall_tokens(sess)
    rec.check("answer rendered", answer_rendered)
    m = sess.injection.match
    post: list[dict[str, Any]] = []
    if sess.replayed and m is not None:
        post = postconditions(m, rec.calls)
        for p in post:
            rec.check(f"postcondition {p['target']}", p["ok"], p["status"])
    ms = round((time.perf_counter() - rec.t0) * 1000, 1)
    learned = None
    if sess.mode == "on" and rec.calls:
        row = rec.save()
        proc = synth.synthesize(row, sess.principal.oid)
        if proc:
            learned = synth.upsert(proc)
            graph.rebuild()
        if sess.replayed and m is not None and row["exit_code"] not in (0, 3):
            with store.LOCK, store.conn() as c:
                c.execute("update pm_procedures set failed_runs = failed_runs + 1, updated_at = ? where procedure_id = ?",
                          (now(), m.procedure["procedure_id"]))
                c.commit()
    base = baseline(rec.template())
    helped = bool(sess.replayed and all(p["ok"] for p in post) and base["tool_calls"] is not None
                  and len(rec.calls) <= base["tool_calls"])
    reason = ("replayed" if sess.replayed else
              "no match" if m is None else
              ("preconditions unmet: " + "; ".join(sess.unmet)) if sess.unmet else
              ("gaps: " + "; ".join(sess.gaps)) if sess.gaps else "matched, planner used")
    if sess.injection.stage in ("timeout", "disabled"):
        reason = sess.injection.stage
    rid = uuid.uuid4().hex[:20]
    with store.LOCK, store.conn() as c:
        c.execute("""insert into pm_recalls (recall_id, at, actor_audit_id, intent_key, procedure_id, stage, mode, replayed, helped, reason,
                     tool_calls, baseline_tool_calls, tokens, baseline_tokens, ms, baseline_ms, recall_ms)
                     values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (rid, now(), sess.principal.audit_id, scrub.intent_key(rec.template()), m.procedure["procedure_id"] if m else None,
                   sess.injection.stage, sess.mode, int(sess.replayed), int(helped), reason[:200], len(rec.calls), base["tool_calls"],
                   rec.tokens, base["tokens"], ms, base["ms"], sess.injection.ms))
        c.commit()
    append_audit(sess.principal.audit_id, "memory", "recall", m.procedure["procedure_id"] if m else "none",
                 "REPLAY" if sess.replayed else ("SKIP" if m else "MISS"),
                 f"stage={sess.injection.stage}; mode={sess.mode}; calls={len(rec.calls)}; "
                 f"baseline={base['tool_calls'] if base['tool_calls'] is not None else '-'}; {reason[:120]}")
    return {**sess.summary(), "helped": helped, "learned": learned, "recall_id": rid}


def recall_tokens(sess: MemorySession) -> int:
    return (len(sess.injection.block) + 3) // 4


def baseline(template: str) -> dict[str, float | None]:
    """Average cost of runs of this intent WITHOUT memory (what replay is compared against)."""
    r = store.rows("""select avg(tool_calls) calls, avg(tokens) tokens, avg(ms) ms, count(*) n from pm_traces
                      where intent_key = ? and memory_used = 0 and exit_code in (0, 3)""", (scrub.intent_key(template),))
    r0 = r[0] if r else {}
    if not r0 or not r0.get("n"):
        return {"tool_calls": None, "tokens": None, "ms": None}
    return {"tool_calls": r0["calls"], "tokens": r0["tokens"], "ms": r0["ms"]}


def savings_report(limit: int = 500) -> dict[str, Any]:
    rows = store.rows("select * from pm_recalls order by at desc limit ?", (limit,))
    rep = [r for r in rows if r["replayed"]]

    def avg(xs: list[float]) -> float | None:
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 2) if xs else None

    return {"recalls": len(rows), "replayed": len(rep), "helped": sum(r["helped"] for r in rows),
            "not_helped": len(rows) - sum(r["helped"] for r in rows),
            "avg_tool_calls_replay": avg([r["tool_calls"] for r in rep]),
            "avg_tool_calls_baseline": avg([r["baseline_tool_calls"] for r in rep]),
            "avg_ms_replay": avg([r["ms"] for r in rep]), "avg_ms_baseline": avg([r["baseline_ms"] for r in rep]),
            "avg_recall_ms": avg([r["recall_ms"] for r in rows]),
            "by_stage": {s: sum(1 for r in rows if r["stage"] == s) for s in {r["stage"] for r in rows}}}
