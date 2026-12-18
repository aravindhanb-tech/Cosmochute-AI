"""Layer 5: durable execution for long-running kernel work and multi-day human-review pauses.

The LangGraph review thread (kernel/review.py) is already checkpointed; this layer adds a durable run record and a durable
timer around each pause, behind one Runner interface with three backends:

  local          (default) in-process: SQLite run table + the LangGraph SQLite checkpoints. Survives restarts: recover()
                 re-attaches every paused review after a worker restart. No services needed.
  temporal       temporalio worker (backend/aios/kernel/durable/temporal_worker.py): one ApprovalWait workflow per change,
                 durable timer + "decided" signal. COSMO_DURABLE=temporal and TEMPORAL_ADDRESS.
  stepfunctions  AWS Step Functions (infra/aws/approval_wait.asl.json): waitForTaskToken with the review deadline.
                 COSMO_DURABLE=stepfunctions and COSMO_APPROVAL_STATE_MACHINE_ARN (ap-south-1 in production).

Security: the commit itself always runs inside the person's own signed-in request (Inspect Diff -> Approve & Commit with
the idempotency key and diff hash). Durable backends only wait and expire; they never hold a user token.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger("cosmo.durable")
ROOT = Path(__file__).resolve().parents[4]
_LOCK = threading.Lock()
DEFAULT_WAIT_S = 7 * 24 * 3600            # a review may stay open for days


@dataclass
class Run:
    run_id: str
    kind: str
    thread_id: str
    actor_id: str
    status: str                           # waiting | decided | expired | done
    deadline: float
    backend: str
    created: float
    updated: float
    external_ref: str = ""                # Temporal workflow id / Step Functions execution ARN


def _db() -> sqlite3.Connection:
    path = Path(os.getenv("COSMO_DURABLE_DB") or (ROOT / "state" / "durable.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    c.execute("""create table if not exists durable_runs (run_id text primary key, kind text, thread_id text, actor_id text,
                 status text, deadline real, backend text, created real, updated real, external_ref text default '')""")
    return c


def _save(r: Run) -> None:
    with _LOCK, _db() as c:
        c.execute("insert or replace into durable_runs values (?,?,?,?,?,?,?,?,?,?)",
                  (r.run_id, r.kind, r.thread_id, r.actor_id, r.status, r.deadline, r.backend, r.created, r.updated, r.external_ref))


def get(run_id: str) -> Run | None:
    with _LOCK, _db() as c:
        row = c.execute("select * from durable_runs where run_id=?", (run_id,)).fetchone()
    return Run(**dict(row)) if row else None


def runs(status: str | None = None) -> list[Run]:
    with _LOCK, _db() as c:
        rows = c.execute("select * from durable_runs" + (" where status=?" if status else "") + " order by created",
                         (status,) if status else ()).fetchall()
    return [Run(**dict(r)) for r in rows]


class Runner(Protocol):
    name: str

    def start(self, run: Run) -> str: ...
    def decided(self, run: Run, decision: str) -> None: ...


class LocalRunner:
    """In-process: the run record and LangGraph checkpoint are the durable state; expiry is swept on demand."""
    name = "local"

    def start(self, run: Run) -> str:
        return ""

    def decided(self, run: Run, decision: str) -> None:
        return None


class TemporalRunner:
    name = "temporal"

    def __init__(self) -> None:
        from backend.aios.kernel.durable import temporal_worker

        self.tw = temporal_worker

    def start(self, run: Run) -> str:
        return self.tw.start_wait(run.run_id, run.deadline - time.time())

    def decided(self, run: Run, decision: str) -> None:
        self.tw.signal_decided(run.external_ref or run.run_id, decision)


class StepFunctionsRunner:
    name = "stepfunctions"

    def __init__(self) -> None:
        from backend.aios.kernel.durable import stepfunctions

        self.sf = stepfunctions

    def start(self, run: Run) -> str:
        return self.sf.start_wait(run.run_id, int(run.deadline - time.time()))

    def decided(self, run: Run, decision: str) -> None:
        self.sf.send_decision(run.run_id, decision)


def backend_name() -> str:
    return (os.getenv("COSMO_DURABLE") or "local").strip().lower()


def runner() -> Runner:
    name = backend_name()
    try:
        if name == "temporal":
            return TemporalRunner()
        if name == "stepfunctions":
            return StepFunctionsRunner()
    except Exception as e:                  # a missing service never blocks the review itself: the local record still holds it
        log.warning("durable backend %s unavailable (%s); using local", name, type(e).__name__)
    return LocalRunner()


def pause(kind: str, run_id: str, thread_id: str, actor_id: str, wait_s: int | None = None) -> Run:
    """Record a paused workflow (e.g. a staged change at interrupt()) and start its durable wait."""
    from backend.aios import observability as obs

    existing = get(run_id)
    if existing and existing.status == "waiting":
        return existing
    now = time.time()
    r = runner()
    run = Run(run_id, kind, thread_id, actor_id, "waiting", now + (wait_s or DEFAULT_WAIT_S), r.name, now, now)
    with obs.span("durable.pause", obs.CHAIN, durable__backend=r.name, durable__kind=kind):
        try:
            run.external_ref = r.start(run) or ""
        except Exception as e:
            log.warning("durable start failed on %s (%s); kept locally", r.name, type(e).__name__)
            run.backend = "local"
    _save(run)
    return run


def finish(run_id: str, decision: str) -> Run | None:
    run = get(run_id)
    if run is None:
        return None
    run.status = "expired" if decision == "expired" else ("decided" if decision in ("approve", "reject") else "done")
    run.updated = time.time()
    try:
        if run.backend != "local":
            runner().decided(run, decision)
    except Exception as e:
        log.warning("durable signal failed (%s)", type(e).__name__)
    _save(run)
    return run


def recover() -> list[dict[str, Any]]:
    """After a worker restart: every waiting run whose LangGraph checkpoint still holds its interrupt is live again."""
    from backend.aios.kernel import review

    review.reset()                                # a fresh process: rebuild the graph from the durable checkpointer
    out = []
    for run in runs("waiting"):
        if run.kind != "review":
            continue
        aid = run.run_id
        out.append({"run_id": aid, "waiting": review.waiting(aid) is not None, "deadline": run.deadline})
    return out


def sweep(now: float | None = None) -> list[str]:
    """Expire reviews past their deadline (local backend; Temporal / Step Functions call expire() from their timers)."""
    t = now or time.time()
    return [r.run_id for r in runs("waiting") if r.deadline <= t and expire(r.run_id)]


def expire(run_id: str) -> bool:
    """Close a review whose wait ran out. Needs no user credential: it only cancels the staged change."""
    from backend.aios import gate

    run = get(run_id)
    if run is None or run.status != "waiting":
        return False
    try:
        row = gate._row(run_id)
        if row is not None and row["status"] in ("staged", "inspected"):
            with gate.LOCK, gate.conn() as c:
                c.execute("update aios_approvals set status = 'expired' where approval_id = ?", (run_id,))
                c.commit()
            from backend.core.store import append_audit

            append_audit(run.actor_id, "aios", "durable:expire", run_id, "EXPIRED", "review wait ran out")
    except Exception as e:
        log.warning("expire failed (%s)", type(e).__name__)
        return False
    finish(run_id, "expired")
    return True


def describe() -> dict[str, Any]:
    return {"backend": backend_name(), "waiting": len(runs("waiting")), "runs": [asdict(r) for r in runs()[-5:]]}


def to_json(r: Run) -> str:
    return json.dumps(asdict(r))
