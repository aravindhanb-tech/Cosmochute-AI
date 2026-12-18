"""Operational risk scoring with classical ML, no generative model.

ci_risk(history, current)
  Isolation Forest (scikit-learn, fixed seed) fitted on the project's own recent pipelines: how long each ran,
  when it started, whether it failed, the failure streak before it. Scores the pipeline asked about and says in
  plain words what is unusual (ran 3x longer than usual, 4th failure in a row, ...). Fewer than 8 past pipelines:
  no score, and it says so; nothing is ever compared against made-up data.

milestone_risk(requirements)
  WayPoint items: share blocked / in review / overdue, with the items that drive it."""

from __future__ import annotations

import datetime as dt
from typing import Any

import numpy as np

MIN_HISTORY = 8


def _ts(s: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


def _duration(p: dict[str, Any]) -> float | None:
    if isinstance(p.get("duration"), (int, float)):
        return float(p["duration"])
    a, b = _ts(p.get("created_at")), _ts(p.get("updated_at") or p.get("finished_at"))
    return max(0.0, (b - a).total_seconds()) if a and b else None


def _features(seq: list[dict[str, Any]]) -> tuple[np.ndarray, list[int]]:
    """Oldest first. One row per pipeline with a known duration; returns rows and their indexes in `seq`."""
    rows, idx, streak = [], [], 0
    for i, p in enumerate(seq):
        failed = 1.0 if str(p.get("status")) == "failed" else 0.0
        d = _duration(p)
        t = _ts(p.get("created_at"))
        if d is not None and t is not None:
            rows.append([np.log1p(d), t.hour + t.minute / 60, float(t.weekday() >= 5), failed, float(streak)])
            idx.append(i)
        streak = streak + 1 if failed else 0
    return np.array(rows, dtype=float), idx


def ci_risk(history: list[dict[str, Any]], current: dict[str, Any] | None = None) -> dict[str, Any]:
    pipes = sorted([p for p in history or [] if p.get("created_at")], key=lambda p: str(p["created_at"]))
    cur_id = (current or {}).get("id")
    if current and not any(p.get("id") == cur_id for p in pipes):
        pipes.append(current)
    if len(pipes) < MIN_HISTORY + 1:
        return {"scored": False, "reason": f"only {max(0, len(pipes) - 1)} earlier pipelines; {MIN_HISTORY} are needed to tell what is unusual",
                "n_history": max(0, len(pipes) - 1)}
    X, idx = _features(pipes)
    pos = next((k for k, i in enumerate(idx) if pipes[i].get("id") == cur_id), len(idx) - 1) if cur_id is not None else len(idx) - 1
    if len(X) < MIN_HISTORY + 1 or pos < 0:
        return {"scored": False, "reason": "pipeline durations aren't available", "n_history": len(X)}
    from sklearn.ensemble import IsolationForest

    train = np.delete(X, pos, axis=0)
    forest = IsolationForest(n_estimators=200, random_state=0, contamination="auto").fit(train)
    raw = float(-forest.score_samples(X[pos:pos + 1])[0])          # higher = more unusual (about 0.35 .. 0.8)
    base = -forest.score_samples(train)
    pct = float((base < raw).mean())                                # share of past pipelines less unusual than this one
    row = X[pos]
    why = []
    med = float(np.median(np.expm1(train[:, 0])))
    dur = float(np.expm1(row[0]))
    if med > 0 and dur >= 2 * med:
        why.append(f"ran {dur / med:.1f}x longer than usual ({_fmt(dur)} vs {_fmt(med)})")
    if med > 0 and dur <= med / 3 and row[3]:
        why.append(f"failed early, after {_fmt(dur)} (usually {_fmt(med)})")
    if row[4] >= 2:
        why.append(f"{int(row[4]) + 1} failures in a row on this project")
    rate = float(train[-10:, 3].mean())
    if row[3] and rate <= 0.1:
        why.append("failures are rare here (most recent pipelines passed)")
    level = "high" if pct >= 0.9 or row[4] >= 3 else "medium" if pct >= 0.7 or why else "low"
    return {"scored": True, "level": level, "percentile": round(pct, 2), "score": round(raw, 3), "unusual": why,
            "n_history": len(train), "recent_failure_rate": round(rate, 2), "model": "Isolation Forest (scikit-learn)"}


def _fmt(s: float) -> str:
    return f"{s / 60:.0f} min" if s >= 90 else f"{s:.0f} s"


def milestone_risk(requirements: list[dict[str, Any]]) -> dict[str, Any]:
    reqs = [r for r in requirements or [] if r]
    if not reqs:
        return {"scored": False, "reason": "no WayPoint items"}
    blocked = [r for r in reqs if "block" in str(r.get("status") or "").lower()]
    review = [r for r in reqs if "review" in str(r.get("status") or "").lower()]
    today = dt.date.today()
    overdue = [r for r in reqs if (d := _ts(r.get("due") or r.get("due_date"))) and d.date() < today
               and "done" not in str(r.get("status") or "").lower()]
    score = (2 * len(blocked) + len(overdue) + 0.5 * len(review)) / (2 * len(reqs))
    return {"scored": True, "level": "high" if score >= 0.5 else "medium" if score >= 0.2 else "low", "score": round(min(1.0, score), 2),
            "blocked": [r.get("req_id") for r in blocked], "overdue": [r.get("req_id") for r in overdue],
            "in_review": [r.get("req_id") for r in review]}
