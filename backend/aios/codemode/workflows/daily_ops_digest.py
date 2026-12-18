"""daily_ops_digest: the morning brief, as one deterministic workflow.

Steps (each a READ through the credential proxy, each skipped cleanly when this person hasn't connected that app):
  1. calendar.meetings          today's meetings in the person's local day
  2. calendar.meeting_detail    each meeting in full: attendees with RSVP, join link, agenda (or the empty-agenda note)
  3. approvals.pending          Cosmo's approval queue: the exact number waiting for this person
  4. gitlab.list_mrs            open merge requests with pipeline status and the requirement ids they mention
  5. waypoint.requirement       the WayPoint items named by merge requests whose pipeline failed: what they block

Never a document search: a brief reads live apps only, so it carries no document Sources.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from typing import Any

MAX_MEETINGS = 8
MAX_BLOCKED = 10
FAILED = {"failed", "canceled", "cancelled"}
TOOLS = ("calendar.meetings", "calendar.meeting_detail", "approvals.pending", "gitlab.list_mrs", "waypoint.requirement")
APP = {"calendar": "Outlook Calendar", "approvals": "Approvals", "gitlab": "GitLab", "waypoint": "WayPoint"}


def day_window(tz_offset_min: int | None, day: str = "") -> tuple[str, str, str]:
    """(date, start, end) of the person's local day: start/end as UTC ISO for the calendar query."""
    tz = dt.timezone(dt.timedelta(minutes=-(tz_offset_min or 0)))
    d = dt.date.fromisoformat(day) if day else dt.datetime.now(tz).date()
    start = dt.datetime.combine(d, dt.time(0), tz).astimezone(dt.timezone.utc)
    return d.isoformat(), start.strftime("%Y-%m-%dT%H:%M:%SZ"), (start + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def script(paths: dict[str, str], cal_args: dict[str, Any]) -> str:
    """The sandbox script. Only tools this person can use are bound; a missing one returns null instead of failing."""
    bind = ", ".join(f"{json.dumps(t)}: (a) => {p}(a)" for t, p in paths.items())
    return f"""
const T = {{{bind}}};
const call = async (t, a) => {{ const f = T[t]; if (!f) return null; try {{ return await f(a); }} catch (e) {{ return null; }} }};
const cal = await call("calendar.meetings", {json.dumps(cal_args)});
const ids = ((cal && cal.meetings) || []).filter((m) => !m.cancelled).slice(0, {MAX_MEETINGS}).map((m) => m.event_id).filter(Boolean);
for (const id of ids) {{ await call("calendar.meeting_detail", {{ event_id: id }}); }}
await call("approvals.pending", {{}});
const mrs = await call("gitlab.list_mrs", {{}});
const failing = ((mrs && mrs.items) || []).filter((m) => {json.dumps(sorted(FAILED))}.includes(String(m.ci || "").toLowerCase()));
const linked = [...new Set(failing.flatMap((m) => m.linked_ids || []))].slice(0, {MAX_BLOCKED});
for (const r of linked) {{ await call("waypoint.requirement", {{ req_id: r }}); }}
return {{ meetings: ids.length, failing: failing.length, linked: linked.length }};
"""


def _host_steps(proxy: Any, cal_args: dict[str, Any]) -> None:
    """The same steps as the script, on the host, through the same proxy (used when the sandbox runtime is missing)."""
    def call(tool: str, args: dict[str, Any]) -> Any:
        if tool not in proxy.allowed:
            return None
        try:
            return proxy.handle(tool, args)
        except Exception:
            return None

    cal = call("calendar.meetings", cal_args) or {}
    ids = [m.get("event_id") for m in (cal.get("meetings") or []) if not m.get("cancelled") and m.get("event_id")][:MAX_MEETINGS]
    for eid in ids:
        call("calendar.meeting_detail", {"event_id": eid})
    call("approvals.pending", {})
    mrs = call("gitlab.list_mrs", {}) or {}
    failing = [m for m in mrs.get("items") or [] if str(m.get("ci") or "").lower() in FAILED]
    linked = list(dict.fromkeys(x for m in failing for x in m.get("linked_ids") or []))[:MAX_BLOCKED]
    for rid in linked:
        call("waypoint.requirement", {"req_id": rid})


def digest(calls: list[dict[str, Any]], date: str, window: str) -> dict[str, Any]:
    """The join, from the proxy's full record (never from what the script condensed)."""
    from backend.aios.codemode.mcp_credential_proxy import scrub

    first = lambda tool: next((scrub((c.get("out") or {}).get("result")) for c in calls if c["tool"] == tool), None)  # noqa: E731
    cal = first("calendar.meetings")
    details = [scrub((c.get("out") or {}).get("result")) for c in calls if c["tool"] == "calendar.meeting_detail"]
    appr = first("approvals.pending")
    mrs = first("gitlab.list_mrs")
    reqs = {}
    for c in calls:
        if c["tool"] == "waypoint.requirement":
            r = scrub((c.get("out") or {}).get("result")) or {}
            if r.get("requirement"):
                reqs[str(r.get("req_id") or "").upper()] = r["requirement"]
    failing, blockers = [], []
    for m in (mrs or {}).get("items") or []:
        if str(m.get("ci") or "").lower() not in FAILED:
            continue
        blocked = [x for x in m.get("linked_ids") or [] if x.upper() in reqs]
        failing.append({**m, "blocks": blocked})
        if blocked:
            blockers.append({"mr": m.get("number"), "title": m.get("title", ""), "url": m.get("html_url") or "", "ci": m.get("ci"),
                             "requirements": [{"req_id": x, "title": reqs[x.upper()].get("title", ""),
                                               "status": reqs[x.upper()].get("status") or reqs[x.upper()].get("verification") or "",
                                               "project": reqs[x.upper()].get("project") or ""} for x in blocked]})
    return {"date": date, "window": window, "meetings": (cal or {}).get("meetings") or [], "calendar": cal, "details": details,
            "approvals": appr, "pending_approvals": int(appr.get("total") or 0) if isinstance(appr, dict) else None,
            "merge_requests": mrs, "open_mrs": len((mrs or {}).get("items") or []) if isinstance(mrs, dict) else None,
            "failing_mrs": failing, "blockers": blockers, "requirements": list(reqs.values())}


def run(actor_id: str, principal: Any, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import codemode
    from backend.aios import observability as obs
    from backend.aios.codemode import mcp_credential_proxy, sdk_generator

    t0 = time.perf_counter()
    date, start, end = day_window(args.get("tz_offset_min"), str(args.get("date") or ""))
    cal_args = {"when": "today", "start": start, "end": end}
    specs = [s for s in sdk_generator.catalog(principal) if s.tool in TOOLS]
    usable = {s.tool for s in specs}
    via, calls, skipped = "host", [], []
    with obs.span("workflow.daily_ops_digest", obs.CHAIN, workflow__tools=len(specs)) as sp:
        if codemode.available():
            res = codemode.run_script(actor_id, principal, script({s.tool: s.path for s in specs}, cal_args),
                                      question="daily_ops_digest", prefixes=None)
            if res.status == "ok":
                via, calls = "sandbox", res.calls
        if via == "host":
            from backend.aios import untrusted

            proxy = mcp_credential_proxy.CredentialProxy(actor_id, principal, usable, untrusted.MODEL)   # reads only
            _host_steps(proxy, cal_args)
            calls = proxy.calls
        sp.set_attribute("workflow.via", via)
        sp.set_attribute("workflow.calls", len(calls))
    for tool in ("calendar.meetings", "approvals.pending", "gitlab.list_mrs"):
        if tool not in usable:
            skipped.append(APP[tool.split(".")[0]])
    out = digest(calls, date, f"{start} → {end}")
    missing = [m for c in calls for m in ((c.get("out") or {}).get("result") or {}).get("missing") or []
               if isinstance(m, dict)] if calls else []
    return {**out, "via": via, "not_connected": skipped, "missing": missing, "ms": round((time.perf_counter() - t0) * 1000, 1),
            "steps": [{"tool": c["tool"], "args": c.get("args") or {}} for c in calls]}
