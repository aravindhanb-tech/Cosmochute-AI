"""Deterministic response synthesizer: one turn's tool results -> typed ui_blocks, the tool-run strip, document Sources
and the executive Markdown. No model calls, ever: the same input always gives the same output.

  synthesize(res, calls) -> {"answer_markdown", "ui_blocks", "tool_run", "sources"}

`calls` is [(tool, args, result)] exactly as the agent ran them (results already permission-checked by the tool layer).
Blocks come only from tools whose result is present; Sources come only from documents that were actually read and cited
(SharePoint / OneDrive, WayPoint documents, the document library) - never from Calendar, Teams, approvals or memory.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from backend.aios.protocol import ui_blocks as U

_RSVP = {"accepted": "Accepted", "tentative": "Tentative", "declined": "Declined", "no response": "Pending", "organizer": "Organizer"}
_DOC_TOOLS = ("sharepoint.ask", "sharepoint.brief", "documents.open_file", "index.answer")
_APP = {"calendar": "Outlook Calendar", "teams": "Teams", "people": "Microsoft 365", "sharepoint": "SharePoint", "documents": "Documents",
        "index": "Documents", "gitlab": "GitLab", "waypoint": "WayPoint", "approvals": "Approvals", "notifications": "Notifications",
        "access": "Microsoft 365", "github": "GitHub", "git": "Git"}
_STATUS = {"ok": "ok", "drafted": "ok", "approval_required": "warn", "skipped": "warn", "blocked": "warn", "denied": "denied",
           "error": "error"}
NO_AGENDA = "No agenda or description was included in this calendar invite."


def _app(tool: str) -> str:
    return _APP.get(tool.split(".")[0], tool.split(".")[0].capitalize())


def _server(tool: str) -> str:
    try:
        from backend.aios import mcp

        return mcp.server_for(tool)
    except Exception:
        return ""


def _person(p: dict[str, Any] | None) -> U.Person:
    p = p or {}
    return U.Person(name=str(p.get("name") or "Unknown"), email=str(p.get("email") or ""))


def _meeting_summary(m: dict[str, Any]) -> U.MeetingSummary:
    return U.MeetingSummary(event_id=str(m.get("event_id") or ""), subject=str(m.get("subject") or "(no subject)"),
                            start=str(m.get("start") or ""), end=str(m.get("end") or ""), timezone=str(m.get("tz") or "UTC"),
                            organizer=_person(m.get("organizer")), online=bool(m.get("online")),
                            teams_meeting=bool(m.get("teams_meeting")), join_url=str(m.get("join_url") or ""),
                            web_link=str(m.get("web_link") or ""), location=str(m.get("location") or ""),
                            attendee_count=len(m.get("attendees") or []), status=str(m.get("show_as") or ""))


def _approval(a: dict[str, Any]) -> U.ApprovalSummary:
    st = "inspected" if a.get("status") == "inspected" else "staged"
    exp = a.get("expires_in")
    return U.ApprovalSummary(approval_id=str(a.get("approval_id") or ""), title=str(a.get("title") or a.get("tool") or ""),
                             tool=str(a.get("tool") or ""), app=_app(str(a.get("tool") or "")) if a.get("tool") else "",
                             target=str(a.get("target") or ""), status=st, inspected=st == "inspected",
                             expires_in_s=int(exp) if isinstance(exp, (int, float)) else None)


# ---------------------------------------------------------------- per tool

def _meeting_detail(r: dict[str, Any]) -> U.MeetingDetailBlock | None:
    e = r.get("meeting")
    if not e:
        return None
    org = (e.get("organizer") or {}).get("email", "").lower()
    agenda = [ln.strip().lstrip("-• ").strip() for ln in str(r.get("agenda") or "").splitlines() if ln.strip()]
    att = [U.Attendee(name=str(a.get("name") or "Unknown"), email=str(a.get("email") or ""),
                      role=a.get("type") if a.get("type") in ("required", "optional", "resource") else "",
                      rsvp=_RSVP.get(str(a.get("response") or ""), "Pending"))  # type: ignore[arg-type]
           for a in e.get("attendees") or [] if not org or (a.get("email") or "").lower() != org]
    related = [U.RelatedItem(source=x["source"], sender=str(x.get("from") or ""), when=str(x.get("when") or ""),
                             text=str(x.get("text") or ""), link=str(x.get("link") or ""))
               for x in r.get("related") or [] if x.get("source") in ("Teams", "Outlook email")]
    status = "Cancelled" if e.get("cancelled") else str(e.get("show_as") or "")
    return U.MeetingDetailBlock(
        event_id=str(e.get("event_id") or ""), subject=str(e.get("subject") or "(no subject)"), start=str(e.get("start") or ""),
        end=str(e.get("end") or ""), timezone=str(e.get("tz") or "UTC"), status=status, importance=str(e.get("importance") or ""),
        recurrence=str(e.get("recurrence") or ""), organizer=_person(e.get("organizer")), you_organized=bool(e.get("you_organized")),
        your_rsvp=_RSVP.get(str(e.get("your_response") or ""), "Pending"),  # type: ignore[arg-type]
        attendees=att, join_url=str(e.get("join_url") or ""),
        location="" if str(e.get("location") or "").lower().startswith("microsoft teams") else str(e.get("location") or ""),
        web_link=str(e.get("web_link") or ""), agenda=agenda[:30], agenda_note="" if agenda else NO_AGENDA,
        attachments=[str(a.get("name") or "attachment") for a in r.get("attachments") or []], related=related)


def _teams(tool: str, r: dict[str, Any]) -> U.TeamsSummaryBlock:
    kind = "mentions" if tool == "teams.mentions" else "chats" if tool == "teams.chats" else "messages"
    raw = r.get("mentions") or r.get("messages") or r.get("items") or []
    if kind == "chats":
        items = [U.TeamsItem(ref=str(c.get("ref") or ""), chat_id=str(c.get("chat_id") or c.get("id") or ""),
                             where=str(c.get("name") or ""), sender=str((c.get("last") or {}).get("from") or ""),
                             when=str((c.get("last") or {}).get("when") or ""), snippet=str((c.get("last") or {}).get("snippet") or ""),
                             web_url=str(c.get("web_url") or "")) for c in r.get("chats") or []]
    else:
        items = [U.TeamsItem(ref=str(m.get("ref") or ""), chat_id=str(m.get("chat_id") or ""), where=str(m.get("where") or ""),
                             sender=str(m.get("from") or ""), when=str(m.get("when") or ""), snippet=str(m.get("snippet") or ""),
                             web_url=str(m.get("web_url") or "")) for m in raw]
    return U.TeamsSummaryBlock(kind=kind, window=str(r.get("window") or ""), total=int(r.get("total") or len(items)), items=items[:25])


def _mr(p: dict[str, Any]) -> U.MRItem:
    return U.MRItem(mr_iid=int(p.get("number") or 0), title=str(p.get("title") or ""), state=str(p.get("state") or ""),
                    draft=bool(p.get("draft")), author=str(p.get("author") or ""), source_branch=str(p.get("head_ref") or ""),
                    target_branch=str(p.get("base_ref") or ""), pipeline_status=str(p.get("ci") or ""),
                    merge_status=str(p.get("merge_status") or ""), web_url=str(p.get("html_url") or ""),
                    blocks=[str(x) for x in p.get("blocks") or []][:10])


def _expand(calls: list[tuple[str, dict[str, Any], Any]]) -> list[tuple[str, dict[str, Any], Any]]:
    """The morning brief workflow carries the results of the reads it made: render them as those reads."""
    out: list[tuple[str, dict[str, Any], Any]] = []
    for t, a, r in calls:
        if t != "brief.daily_ops" or not isinstance(r, dict):
            out.append((t, a, r))
            continue
        if r.get("calendar") is not None:
            out.append(("calendar.meetings", {"when": "today"}, {**r["calendar"], "meetings": r.get("meetings") or []}))
        out += [("calendar.meeting_detail", {}, d) for d in r.get("details") or [] if isinstance(d, dict)]
        if r.get("approvals") is not None:
            out.append(("approvals.pending", {}, r["approvals"]))
        if r.get("merge_requests") is not None:
            out.append(("gitlab.list_mrs", {}, {"items": r.get("failing_mrs") or [], "_brief": True}))
        if r.get("requirements"):
            out.append(("waypoint.requirement", {}, {"requirements": [{"req_id": q.get("req_id") or q.get("id"), **q}
                                                                      for q in r["requirements"] if isinstance(q, dict)]}))
        out.append(("_brief_totals", {}, r))
    return out


def _gitlab(tool: str, r: dict[str, Any]) -> U.GitLabMRStatusBlock | None:
    if tool == "gitlab.mr_inspect" and r.get("mr"):
        return U.GitLabMRStatusBlock(
            items=[_mr(r["mr"])],
            files=[U.MRFile(path=str(f.get("filename") or f.get("path") or ""), additions=int(f.get("additions") or 0),
                            deletions=int(f.get("deletions") or 0)) for f in r.get("files") or []][:100],
            pipelines=[U.Pipeline(pipeline_id=int(p.get("id") or 0), status=str(p.get("status") or ""), ref=str(p.get("ref") or ""),
                                  web_url=str(p.get("html_url") or "")) for p in r.get("pipelines") or []][:10])
    if tool == "gitlab.list_mrs":
        return U.GitLabMRStatusBlock(items=[_mr(p) for p in r.get("items") or [] if p.get("provider", "gitlab") == "gitlab"][:25])
    if tool == "gitlab.pipelines":
        return U.GitLabMRStatusBlock(pipelines=[U.Pipeline(pipeline_id=int(p.get("id") or 0), status=str(p.get("status") or ""),
                                                           ref=str(p.get("ref") or ""), web_url=str(p.get("html_url") or ""))
                                                for p in r.get("items") or []][:10])
    return None


def _waypoint(tool: str, r: dict[str, Any]) -> U.WayPointMilestoneBlock | None:
    items: list[U.WayPointItem] = []
    reqs = r.get("requirements") or ([r.get("requirement")] if isinstance(r.get("requirement"), dict) else [])
    for q in reqs:
        if q and q.get("req_id"):
            items.append(U.WayPointItem(waypoint_task_id=str(q["req_id"]), title=str(q.get("title") or ""),
                                        project=str(q.get("project") or ""), status=str(q.get("verification") or q.get("status") or ""),
                                        updated_at=str(q.get("updated_at") or "")))
    for c in r.get("change_requests") or []:
        if c.get("crn_id"):
            items.append(U.WayPointItem(waypoint_task_id=str(c["crn_id"]), kind="change_request",
                                        title=str(c.get("title") or c.get("change_type") or ""), project=str(c.get("project") or ""),
                                        status=str(c.get("status") or ""), updated_at=str(c.get("updated_at") or "")))
    if not items:
        return None
    return U.WayPointMilestoneBlock(project=str(r.get("project") or ""), total=int(r.get("total") or r.get("total_requirements") or len(items)),
                                    items=items[:25])


def _table(t: Any) -> U.Table:
    get = (lambda k: t.get(k)) if isinstance(t, dict) else (lambda k: getattr(t, k, None))
    cols = [str(c) for c in (get("columns") or get("cols") or [])]
    rows = [[str(x) for x in row] for row in (get("rows") or [])][:50]
    return U.Table(caption=str(get("caption") or (f"Page {get('page')}" if get("page") else "")), columns=cols, rows=rows)


def _doc(tool: str, r: dict[str, Any]) -> U.DoclingExcerptBlock | None:
    b = r.get("brief") if tool == "documents.open_file" else r
    if tool == "documents.open_file" and not r.get("found"):
        return None
    if tool == "sharepoint.ask" and r.get("status") != "answered":
        return None
    if not isinstance(b, dict):
        return None
    d = b.get("document") or {}
    pts = b.get("points") or []
    if not d.get("cite") or not pts:
        return None
    return U.DoclingExcerptBlock(doc_id=str(d["cite"]), title=str(d.get("title") or d.get("name") or r.get("filename") or ""),
                                 revision=str(d.get("revision") or ""), web_url=str(d.get("web_url") or ""),
                                 excerpts=[U.Excerpt(n=int(p.get("n") or i + 1), section=str(p.get("section") or ""), text=str(p.get("text") or ""))
                                           for i, p in enumerate(pts)][:20],
                                 tables=[_table(t) for t in (b.get("tables") or r.get("tables") or [])][:10])


def _approval_diff(a: dict[str, Any], status: str) -> U.ApprovalDiffBlock:
    return U.ApprovalDiffBlock(approval_id=str(a.get("approval_id") or ""), title=str(a.get("title") or a.get("tool") or "Change"),
                               tool=str(a.get("tool") or ""), app=_app(str(a.get("tool") or "")) if a.get("tool") else "",
                               target=str(a.get("target") or ""), status=status,
                               summary=[[str(x[0]), str(x[1])] for x in a.get("summary") or []
                                        if isinstance(x, (list, tuple)) and len(x) == 2][:20],
                               warnings=[str(w) for w in a.get("warnings") or []][:5], idempotency_key=str(a.get("idem_key") or ""),
                               diff=str(a.get("diff") or ""), diff_hash=str(a.get("diff_hash") or ""))


# ---------------------------------------------------------------- the turn

def blocks_for(calls: Iterable[tuple[str, dict[str, Any], Any]], os_action: dict[str, Any] | None = None) -> list[Any]:
    calls = _expand([(t, a or {}, r) for t, a, r in calls if t != "documents"])
    out: list[Any] = []
    brief: U.DailyBriefBlock | None = None
    for tool, args, r in calls:
        if not isinstance(r, dict):
            continue
        if tool == "_brief_totals":
            if brief is None:
                brief = U.DailyBriefBlock(title="Today", window=str(r.get("window") or ""))
                out.insert(0, brief)
            if r.get("merge_requests") is not None:
                brief.failing_mrs = len(r.get("failing_mrs") or [])
                brief.blocked_items = list(dict.fromkeys(x for b in r.get("blockers") or [] for q in b.get("requirements") or []
                                                         for x in [str(q.get("req_id") or "")] if x))[:20]
            continue
        if tool in ("calendar.meetings", "calendar.bookings"):
            if brief is None:
                brief = U.DailyBriefBlock(title="Today" if args.get("when") == "today" else "Meetings", window=str(r.get("window") or ""))
                out.append(brief)
            brief.meetings += [_meeting_summary(m) for m in r.get("meetings") or [] if not m.get("cancelled")][:25]
        elif tool in ("calendar.meeting_detail", "calendar.get_meeting_details"):
            b = _meeting_detail(r)
            if b:
                out.append(b)
        elif tool == "approvals.pending":
            if brief is None:
                brief = U.DailyBriefBlock(title="Pending approvals")
                out.append(brief)
            brief.pending_approvals = int(r.get("total") or 0)
            brief.approvals = [_approval(a) for a in r.get("pending") or []][:25]
            out += [_approval_diff(a, "approval_required") for a in r.get("pending") or []][:10]
        elif tool.startswith("teams.") and tool not in ("teams.directory", "teams.members", "teams.post_channel_update"):
            out.append(_teams(tool, r))
        elif tool.startswith("gitlab."):
            b = _gitlab(tool, r)
            if b and not (r.get("_brief") and not b.items):     # the brief shows the GitLab card only when something is failing
                out.append(b)
        elif tool.startswith("waypoint."):
            b = _waypoint(tool, r)
            if b:
                out.append(b)
        elif tool in _DOC_TOOLS:
            b = _doc(tool, r)
            if b:
                out.append(b)
    act = os_action or {}
    appr = act.get("approval") or {}
    if act.get("status") == "approval_required" and appr.get("approval_id") \
            and not any(isinstance(b, U.ApprovalDiffBlock) and b.approval_id == appr["approval_id"] for b in out):
        out.append(_approval_diff({**appr, "tool": appr.get("tool") or act.get("tool", "")}, "approval_required"))
    return out


def tool_run(res: dict[str, Any], calls: Iterable[tuple[str, dict[str, Any], Any]]) -> U.ToolRunStrip:
    steps = ((res.get("agent_trace") or {}).get("steps") or [])
    results = {t: r for t, _a, r in calls if isinstance(r, dict)}
    runs = []
    for s in steps:
        tool = str(s.get("tool") or "")
        r = results.get(tool) or {}
        missing = sorted({str(m.get("permission")) for m in r.get("missing") or [] if m.get("permission")})
        if tool == "brief.daily_ops" and r.get("steps"):     # the brief: show each app it read, not one opaque step
            inner = list(dict.fromkeys(str(x.get("tool") or "") for x in r["steps"] if x.get("tool")))
            runs += [U.ToolRun(tool=t, server=_server(t), app=_app(t), status="ok", ms=float(s.get("ms") or 0) if i == 0 else 0.0,
                               missing_scopes=missing if t.startswith("calendar.") else [],
                               note="part of your morning brief") for i, t in enumerate(inner)]
            continue
        runs.append(U.ToolRun(tool=tool, server=_server(tool), app=_app(tool), status=_STATUS.get(str(s.get("status") or ""), "ok"),  # type: ignore[arg-type]
                              ms=float(s.get("ms") or 0), missing_scopes=missing,
                              note=_jargon_free(str(s.get("human") or ""))))
    return U.ToolRunStrip(calls=runs, total_ms=round(sum(x.ms for x in runs), 1))


def _jargon_free(text: str) -> str:
    return re.sub(r"\bgate(?:d|s)?\b", "check", text, flags=re.I)


def sources_for(res: dict[str, Any], calls: Iterable[tuple[str, dict[str, Any], Any]]) -> list[U.DocumentSource]:
    """Only documents that were actually read and cited this turn."""
    read_docs = any(t in _DOC_TOOLS or t == "documents" or t.startswith("waypoint.document") for t, _a, _r in calls)
    if not read_docs and res.get("route") != "documents":
        return []
    out, seen = [], set()
    for c in res.get("source_cards") or []:
        cite = str(c.get("cite") or "")
        if not cite or cite in seen:
            continue
        seen.add(cite)
        origin = "sharepoint" if cite.startswith("m365:") else "waypoint" if cite.startswith("waypoint") else "library"
        out.append(U.DocumentSource(doc_id=cite, title=str(c.get("title") or c.get("name") or cite), origin=origin,  # type: ignore[arg-type]
                                    url=str(c.get("url") or c.get("web_url") or ""), revision=str(c.get("revision") or ""),
                                    section=str(c.get("section") or "")))
    return out


def markdown_for(blocks: list[Any]) -> str:
    """Plain executive Markdown from blocks alone (used when a turn has no composed answer, and by text-only clients)."""
    parts: list[str] = []
    for b in blocks:
        if isinstance(b, U.DailyBriefBlock):
            if b.meetings or b.title != "Pending approvals":
                lines = [f"**{len(b.meetings)} meeting{'s' if len(b.meetings) != 1 else ''}**" + (f" · {b.window}" if b.window else "")]
                lines += [f"- **{m.subject}** — {m.start[11:16]}–{m.end[11:16]} · organised by {m.organizer.name}" for m in b.meetings[:10]]
                parts.append("\n".join(lines))
            if b.pending_approvals is not None:
                n = b.pending_approvals
                parts.append(f"**{n} pending approval{'s' if n != 1 else ''}.**" + ("" if n else " Nothing is waiting for your review."))
        elif isinstance(b, U.MeetingDetailBlock):
            lines = ["**Meeting Details**", f"**{b.subject}**", f"- **Date & time:** {b.start} – {b.end} ({b.timezone})"]
            if b.status:
                lines.append(f"- **Status:** {b.status}")
            if b.recurrence:
                lines.append(f"- **Recurrence:** {b.recurrence}")
            lines.append(f"- **Where:** {('[Join](' + b.join_url + ')') if b.join_url else (b.location or 'No location or join link in the invite')}")
            lines.append(f"- **Organizer:** {b.organizer.name}" + (f" ({b.organizer.email})" if b.organizer.email else ""))
            lines += ["", f"**Attendees ({len(b.attendees)})**"] + [f"- {a.name} — {a.rsvp}" for a in b.attendees]
            lines += ["", "**Agenda / Notes**"] + ([f"- {x}" for x in b.agenda] or [b.agenda_note])
            parts.append("\n".join(lines))
        elif isinstance(b, U.TeamsSummaryBlock):
            parts.append("\n".join([f"**{b.total} Teams {b.kind}**"] + [f"- **{i.sender}** in *{i.where}* — “{i.snippet[:140]}”" for i in b.items[:8]]))
        elif isinstance(b, U.GitLabMRStatusBlock):
            lines = [f"- !{m.mr_iid} {m.title} · {m.state}" + (f" · pipeline {m.pipeline_status}" if m.pipeline_status else "") for m in b.items[:10]]
            lines += [f"- pipeline {p.pipeline_id} · {p.status} · {p.ref}" for p in b.pipelines[:5]]
            parts.append("\n".join(["**GitLab**"] + lines))
        elif isinstance(b, U.WayPointMilestoneBlock):
            parts.append("\n".join([f"**WayPoint** · {b.total} item{'s' if b.total != 1 else ''}"]
                                   + [f"- **{i.waypoint_task_id}** {i.title}" + (f" · {i.status}" if i.status else "") for i in b.items[:10]]))
        elif isinstance(b, U.DoclingExcerptBlock):
            parts.append("\n".join([f"**{b.title}**" + (f" · rev {b.revision}" if b.revision else "")]
                                   + [f"- {e.text} [{e.n}]" for e in b.excerpts[:8]]))
        elif isinstance(b, U.ApprovalDiffBlock):
            continue          # the approval card renders it; the brief already counts it
    return "\n\n".join(p for p in parts if p.strip())


def synthesize(res: dict[str, Any], calls: list[tuple[str, dict[str, Any], Any]] | None) -> dict[str, Any]:
    calls = list(calls or [])
    blocks = blocks_for(calls, res.get("os_action"))
    answer = str(res.get("answer") or "").strip() or markdown_for(blocks)
    return {"answer_markdown": answer, "ui_blocks": blocks, "tool_run": tool_run(res, calls), "sources": sources_for(res, calls)}
