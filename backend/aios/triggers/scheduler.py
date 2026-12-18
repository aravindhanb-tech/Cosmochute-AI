"""Scheduled workflows: the morning brief (daily_ops_digest) at a set time, for each signed-in person.

Two ways to fire it, one code path:
  * Local (zero-Docker): start() runs an in-process loop when COSMO_DIGEST_SCHEDULE is set, e.g. "09:00 MON-FRI".
    Off when unset. COSMO_DIGEST_TZ_OFFSET_MIN sets the local day (minutes WEST of UTC, the browser's
    getTimezoneOffset() convention); it defaults to this machine's own offset.
  * Cloud: handler(event, context) is an AWS Lambda target for an EventBridge Scheduler schedule
    (cron(0 9 ? * MON-FRI *) with a time zone). The event's "detail" (or the event itself) may carry
    {"workflow": "daily_ops_digest", "tz_offset_min": -330}. Who it runs for always comes from the live sign-in
    store, never from the event: a schedule can't make Cosmo act as someone who isn't signed in.

Each run acts under that person's own delegated Microsoft session (bound for the run, never copied), reads only,
and publishes the result to that person's live stream as a workflow_alert, plus the Teams card payloads for the
Personal Tab. A person gets at most one scheduled brief per local day (idempotency key: workflow, person, date).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
import threading
import time
from typing import Any

log = logging.getLogger("cosmo.scheduler")
_DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
_RAN: dict[str, str] = {}             # idempotency key -> when it ran
_LOCK = threading.Lock()
_STARTED = False


def parse_schedule(spec: str) -> tuple[int, int, set[int]] | None:
    """'09:00 MON-FRI' / '8:30 MON,WED,FRI' / '09:00' (every day) -> (hour, minute, weekdays). None when unusable."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?:\s+([A-Za-z,\-]+))?\s*", spec or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    days: set[int] = set()
    for part in (m.group(3) or "MON-SUN").upper().split(","):
        a, _, b = part.partition("-")
        if a not in _DAYS or (b and b not in _DAYS):
            return None
        i, j = _DAYS.index(a), _DAYS.index(b or a)
        days |= set(range(i, j + 1)) if i <= j else set(range(i, 7)) | set(range(0, j + 1))
    return int(m.group(1)), int(m.group(2)), days


def local_now(tz_offset_min: int, now: dt.datetime | None = None) -> dt.datetime:
    return (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone(dt.timedelta(minutes=-tz_offset_min)))


def is_due(schedule: tuple[int, int, set[int]], local: dt.datetime) -> bool:
    """Due from the scheduled minute until the end of that local day (so a restart at 09:20 still sends it)."""
    h, m, days = schedule
    return local.weekday() in days and (local.hour, local.minute) >= (h, m)


def idem_key(workflow: str, actor_id: str, day: str) -> str:
    return hashlib.sha256(f"{workflow}|{actor_id}|{day}".encode()).hexdigest()[:32]


def _machine_offset() -> int:
    off = dt.datetime.now().astimezone().utcoffset() or dt.timedelta(0)
    return -int(off.total_seconds() // 60)


def build(actor_id: str, principal: Any, tz_offset_min: int | None = None) -> dict[str, Any]:
    """Run the brief for one person and shape it for every surface: blocks, Teams cards, the alert text."""
    from backend.aios import agent
    from backend.aios.codemode import workflows
    from backend.aios.protocol import teams_adapter
    from backend.aios.response import synthesizer

    digest = workflows.run("daily_ops_digest", actor_id, principal, {"tz_offset_min": tz_offset_min})
    blocks = synthesizer.blocks_for([("brief.daily_ops", {}, digest)], None)
    comp = agent.Composer("Summarize today's brief and pending approvals", tz_offset_min=tz_offset_min)
    comp.daily_ops(digest)
    owner = str(getattr(principal, "oid", "") or "")
    cards = [teams_adapter.card_for(b, owner) for b in blocks]
    return {"workflow": "daily_ops_digest", "date": digest["date"], "digest": digest,
            "blocks": [b.model_dump(mode="json") for b in blocks], "teams_cards": cards, "markdown": comp.render(),
            "sources": [], "summary": summary(digest)}


def summary(d: dict[str, Any]) -> str:
    """One line for the alert: counts only (no names, no titles)."""
    parts = []
    if d.get("calendar") is not None:
        n = len([m for m in d.get("meetings") or [] if not m.get("cancelled")])
        parts.append(f"{n} meeting{'s' if n != 1 else ''}")
    if d.get("pending_approvals") is not None:
        n = d["pending_approvals"]
        parts.append(f"{n} pending approval{'s' if n != 1 else ''}")
    if d.get("merge_requests") is not None:
        n = len(d.get("failing_mrs") or [])
        parts.append(f"{n} failing merge request{'s' if n != 1 else ''}")
    if d.get("blockers"):
        n = len({q["req_id"] for b in d["blockers"] for q in b.get("requirements") or []})
        parts.append(f"{n} blocked WayPoint item{'s' if n != 1 else ''}")
    return " · ".join(parts) or "Nothing connected to brief you on yet."


def run_for(msid: str, actor_id: str, tz_offset_min: int | None = None, *, force: bool = False,
            now: dt.datetime | None = None) -> dict[str, Any]:
    """One scheduled run for one signed-in person, under their own session. Skips if already sent today."""
    from backend.aios import identity
    from backend.aios import observability as obs
    from backend.aios.protocol import events
    from backend.connectors import ms_oauth

    off = _machine_offset() if tz_offset_min is None else int(tz_offset_min)
    day = local_now(off, now).date().isoformat()
    key = idem_key("daily_ops_digest", actor_id, day)
    with _LOCK:
        if key in _RAN and not force:
            return {"status": "already_sent", "idempotency_key": key, "date": day}
        _RAN[key] = dt.datetime.now(dt.timezone.utc).isoformat()
    token = ms_oauth.bind_session(msid)
    try:
        with obs.span("trigger.schedule", obs.CHAIN, trigger__workflow="daily_ops_digest"):
            try:
                principal = identity.resolve_principal(actor_id)
            except Exception as e:           # signed out or expired: skip cleanly, try again tomorrow
                with _LOCK:
                    _RAN.pop(key, None)
                return {"status": "not_signed_in", "error_class": type(e).__name__, "date": day}
            out = build(actor_id, principal, off)
            alert = events.publish(actor_id, {"event": "workflow_alert", "id": f"daily_ops_digest:{key}", "app": "Daily brief",
                                              "title": "Your morning brief is ready", "detail": out["summary"], "url": "/",
                                              "urgent": bool(out["digest"].get("blockers")),
                                              "at": dt.datetime.now(dt.timezone.utc).isoformat()})
    finally:
        ms_oauth.unbind(token)
    return {"status": "sent", "idempotency_key": key, "alert": alert, **out}


def run_due(now: dt.datetime | None = None, spec: str | None = None, tz_offset_min: int | None = None) -> list[dict[str, Any]]:
    """Fire the brief for everyone signed in whose scheduled time has passed today (and who hasn't had it)."""
    from backend.connectors import ms_oauth

    sched = parse_schedule(spec if spec is not None else os.environ.get("COSMO_DIGEST_SCHEDULE", ""))
    if not sched:
        return []
    off = _machine_offset() if tz_offset_min is None else int(tz_offset_min)
    if not is_due(sched, local_now(off, now)):
        return []
    results = []
    for s in ms_oauth.active_sessions():
        try:
            results.append({"actor": s["actor_id"], **run_for(s["msid"], s["actor_id"], off, now=now)})
        except Exception as e:               # one person's failure never stops the others
            log.warning("scheduled brief failed (%s)", type(e).__name__)
            results.append({"actor": s["actor_id"], "status": "failed", "error_class": type(e).__name__})
    return results


def handler(event: dict[str, Any] | None, context: Any = None) -> dict[str, Any]:
    """AWS Lambda entry for an EventBridge Scheduler target. The schedule itself decides when; this runs it now."""
    from backend.connectors import ms_oauth

    detail = (event or {}).get("detail") if isinstance((event or {}).get("detail"), dict) else (event or {})
    wf = str(detail.get("workflow") or "daily_ops_digest")
    if wf != "daily_ops_digest":
        return {"status": "unknown_workflow", "workflow": wf}
    off = detail.get("tz_offset_min")
    off = int(off) if isinstance(off, (int, float, str)) and str(off).lstrip("-").isdigit() else None
    runs = []
    for s in ms_oauth.active_sessions():
        try:
            r = run_for(s["msid"], s["actor_id"], off)
        except Exception as e:
            r = {"status": "failed", "error_class": type(e).__name__}
        runs.append({"status": r.get("status"), "date": r.get("date"), "summary": r.get("summary", "")})
    return {"workflow": wf, "runs": runs, "count": len(runs)}


def start() -> bool:
    """Start the local loop when COSMO_DIGEST_SCHEDULE is set. Returns whether it started."""
    global _STARTED
    if _STARTED or not parse_schedule(os.environ.get("COSMO_DIGEST_SCHEDULE", "")):
        return False
    _STARTED = True
    env_off = os.environ.get("COSMO_DIGEST_TZ_OFFSET_MIN", "").strip()
    off = int(env_off) if env_off.lstrip("-").isdigit() else None

    def loop() -> None:
        while True:
            try:
                run_due(tz_offset_min=off)
            except Exception as e:
                log.warning("scheduler tick failed (%s)", type(e).__name__)
            time.sleep(60)

    threading.Thread(target=loop, name="cosmo-digest-scheduler", daemon=True).start()
    return True
