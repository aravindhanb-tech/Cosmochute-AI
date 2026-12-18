"""gitlab_mr_ci_triage (Scenario 4): a GitLab pipeline failed. Why, what it holds up, who can fix it, and when.

Reads (each through the credential proxy, skipped and named when not connected):
  gitlab.pipelines {pipeline_id}   the failed jobs and the end of each job's log (log text is untrusted: quoted only)
  gitlab.list_mrs                  the merge request on that branch, its author and the WayPoint ids it names
  waypoint.requirement             each of those ids: the deliverables the failure is holding up
  people.find                      the merge request author in your Microsoft 365 directory
  calendar.free_busy               the first 30-minute slot today you and they are both free
Stages (only when asked, e.g. from the webhook): calendar.book_meeting, a Teams meeting in that slot, for your review.
Presence isn't read: Teams presence needs a permission Cosmo doesn't ask for, so the free slot stands in for it.
No model anywhere.
"""

from __future__ import annotations

import re
from typing import Any

from backend.aios.codemode.workflows._common import Reader, alert, stage

FAILED = {"failed", "canceled", "cancelled"}


def _job_summary(j: dict[str, Any]) -> dict[str, Any]:
    tail = [ln for ln in j.get("log_tail") or [] if ln.strip()]
    errs = [ln for ln in tail if re.search(r"(?:error|exception|assert|traceback|fatal|panic)|\bfail(?:ed|ure|s)?\b", ln, re.I)]
    return {"name": j.get("name", ""), "stage": j.get("stage", ""), "url": j.get("web_url") or j.get("html_url") or "",
            "error_lines": (errs or tail)[-4:]}


def run(actor_id: str, principal: Any, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import observability as obs

    rd = Reader(actor_id, principal)
    pid = int(args.get("pipeline_id") or 0)
    ref = str(args.get("ref") or "")
    with obs.span("workflow.gitlab_mr_ci_triage", obs.CHAIN, workflow__pipeline=pid):
        if not pid and args.get("mr") and not ref:    # a merge request named: its own branch's pipelines
            m0 = next((m for m in (rd("gitlab.list_mrs", {}) or {}).get("items") or [] if m.get("number") == int(args["mr"])), None)
            ref = str((m0 or {}).get("head_ref") or "")
        recent: dict[str, Any] = {}
        if not pid:                                   # "why is the pipeline failing?": the newest failed one
            recent = rd("gitlab.pipelines", {"ref": ref} if ref else {}) or {}
            pid = int(next((x.get("id") for x in recent.get("items") or [] if str(x.get("status")) in FAILED), 0) or 0)
            if not pid:
                return {"title": "No failed pipeline", "no_failure": True, "steps": rd.steps(), "sources": [],
                        "not_connected": sorted({t.split(".")[0] for t in rd.skipped}), "failed_jobs": [], "blocked": []}
        pipe = rd("gitlab.pipelines", {"pipeline_id": pid})
        detail = (rd.raw("gitlab.pipelines") or [{}])[-1] or {}
        d = detail.get("detail") or {}
        pipeline = d.get("pipeline") or ((pipe or {}).get("items") or [{}])[0]
        ref = ref or str(pipeline.get("ref") or "")
        jobs = [_job_summary(j) for j in d.get("failed") or []]
        mrs = rd("gitlab.list_mrs", {}) or {}
        want = int(args.get("mr") or 0)
        mr = next((m for m in mrs.get("items") or [] if (want and m.get("number") == want) or (not want and ref and m.get("head_ref") == ref)), None)
        blocked = []
        for rid in (mr or {}).get("linked_ids") or []:
            r = rd("waypoint.requirement", {"req_id": rid}) or {}
            if r.get("requirement"):
                q = r["requirement"]
                blocked.append({"req_id": rid, "title": q.get("title", ""), "status": q.get("status") or q.get("verification") or "",
                                "project": q.get("project") or ""})
        author = str(args.get("author_name") or (mr or {}).get("author") or "")
        owner = None
        match = None
        if author:
            from backend.aios.ml import entities as ent

            ppl = (rd("people.find", {"name": author}) or {}).get("people") or []
            res = ent.resolve(author, ppl)                       # RapidFuzz: one clear match, or nobody
            owner = res.best if res.status == "match" else (ppl[0] if len(ppl) == 1 else None)
            match = {"status": res.status if owner or res.status != "match" else "none", "score": res.score,
                     "alternatives": [x.get("name") for x in res.alternatives][:3]}
        history = (recent.get("items") if recent else None) or (rd("gitlab.pipelines", {"ref": ref} if ref else {}) or {}).get("items") or []
        from backend.aios.ml import risk as _risk

        with obs.span("ml.ci_risk", obs.TOOL, ml__model="IsolationForest", ml__history=len(history)):
            risk = _risk.ci_risk(history, {**pipeline, "id": pid} if pipeline.get("created_at") else None)
        slot = None
        if owner and owner.get("email"):
            fb = rd("calendar.free_busy", {"people": [owner["email"]], "day": "today", "duration": 30,
                                           "tz_offset_min": args.get("tz_offset_min")}) or {}
            slot = (fb.get("slots") or [None])[0]
    n = (mr or {}).get("number")
    title = f"Pipeline {pid} failed" + (f" on !{n} {mr.get('title', '')}" if mr else f" on {ref}" if ref else "")
    out = {"pipeline": {"id": pid, "ref": ref, "status": pipeline.get("status") or "failed", "url": pipeline.get("web_url") or pipeline.get("html_url") or ""},
           "failed_jobs": jobs, "merge_request": mr, "blocked": blocked, "owner": owner, "slot": slot, "title": title,
           "risk": risk, "owner_match": match,
           "not_connected": sorted({t.split(".")[0] for t in rd.skipped}), "steps": rd.steps(), "sources": []}
    if args.get("stage_invite") and owner and slot:
        body = "\n".join([title, *(f"- {j['name']} ({j['stage']}): {' | '.join(j['error_lines'])[:300]}" for j in jobs[:5]),
                          *(f"- Blocks WayPoint {b['req_id']} {b['title']}" for b in blocked)])
        out["invite"] = stage(actor_id, principal, "calendar.book_meeting",
                              {"subject": f"Fix failing pipeline{f' on !{n}' if n else ''}"[:120], "attendees": [owner["email"]],
                               "start": slot.get("start"), "duration": 30, "online": True, "body": body[:3000],
                               "tz_offset_min": args.get("tz_offset_min")}, thread=f"ci:{pid}")
    if args.get("notify"):
        detail_txt = f"{len(jobs)} failed job{'s' if len(jobs) != 1 else ''}" + (f" · blocks {', '.join(b['req_id'] for b in blocked)}" if blocked else "") \
            + (" · a fix-up meeting is ready for your review" if (out.get("invite") or {}).get("approval") else "")
        out["alert"] = alert(actor_id, f"ci:{pid}", "GitLab", title, detail_txt, urgent=bool(blocked))
    return out
