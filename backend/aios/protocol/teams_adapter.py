"""The same ui_blocks every Cosmo client renders, as Microsoft Teams Adaptive Cards (schema 1.5).

  card_for(block, owner_oid)      one block -> one card
  cards_for(turn, owner_oid)      a TurnResponse -> its answer card plus one card per block

Approval blocks reuse teams_cards.approval_card, so Teams keeps the same per-person two-step review (Inspect Diff ->
Approve & Commit, checked again on the server). Sources appear only when the turn actually read documents.
"""

from __future__ import annotations

from typing import Any

from pydantic import TypeAdapter

from backend.aios.protocol import teams_cards as T, ui_blocks as U

_BLOCK = TypeAdapter(U.UIBlock)


def _facts(rows: list[tuple[str, str]]) -> dict[str, Any]:
    return {"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in rows if v]}


def _when(start: str, end: str, tz: str) -> str:
    return f"{start[:10]} {start[11:16]}–{end[11:16]} ({tz})" if len(start) >= 16 and len(end) >= 16 else start


def _brief(b: U.DailyBriefBlock) -> dict[str, Any]:
    body = [T._text(b.title, size="Medium", weight="Bolder")]
    if b.meetings or b.pending_approvals is None:
        body.append(T._text(f"{len(b.meetings)} meeting{'s' if len(b.meetings) != 1 else ''}" + (f" · {b.window}" if b.window else ""),
                            isSubtle=True, spacing="None"))
    for m in b.meetings[:10]:
        body.append(T._text(f"**{m.subject}** — {_when(m.start, m.end, m.timezone)} · {m.organizer.name}", spacing="Small"))
    if b.pending_approvals is not None:
        n = b.pending_approvals
        body.append(T._text(f"{n} pending approval{'s' if n != 1 else ''}", weight="Bolder"))
        body += [T._text(f"• {a.title}" + (f" · {a.target}" if a.target else ""), spacing="Small") for a in b.approvals[:10]]
    if b.failing_mrs is not None:
        n = b.failing_mrs
        body.append(T._text(f"{n} merge request{'s' if n != 1 else ''} with a failing pipeline"
                            + (f" · blocking {', '.join(b.blocked_items[:6])}" if b.blocked_items else ""), weight="Bolder"))
    return T._card(body, T._app_link("/"))


def _meeting(b: U.MeetingDetailBlock) -> dict[str, Any]:
    body = [T._text("Meeting Details", isSubtle=True), T._text(b.subject, size="Medium", weight="Bolder", spacing="None"),
            _facts([("Date & time", _when(b.start, b.end, b.timezone)), ("Status", b.status), ("Recurrence", b.recurrence),
                    ("Organizer", b.organizer.name + (f" ({b.organizer.email})" if b.organizer.email else "")),
                    ("Location", b.location)])]
    if b.attendees:
        body.append(T._text(f"Attendees ({len(b.attendees)})", weight="Bolder"))
        body.append(_facts([(a.name, a.rsvp) for a in b.attendees[:30]]))
    body.append(T._text("Agenda / Notes", weight="Bolder"))
    body += [T._text(f"• {x}", spacing="Small") for x in b.agenda[:15]] or [T._text(b.agenda_note, isSubtle=True)]
    for r in b.related[:5]:
        body.append(T._text(f"{r.source} · {r.sender}: {r.text[:160]}", isSubtle=True, spacing="Small"))
    actions = [{"type": "Action.OpenUrl", "title": "Join meeting", "url": b.join_url}] if b.join_url.startswith("https://") else []
    return T._card(body, actions + T._app_link("/"))


def _teams(b: U.TeamsSummaryBlock) -> dict[str, Any]:
    body = [T._text(f"Teams {b.kind}" + (f" · {b.window}" if b.window else ""), weight="Bolder")]
    body += [T._text(f"**{i.sender}** in {i.where}: {i.snippet[:160]}", spacing="Small") for i in b.items[:10]]
    return T._card(body)


def _gitlab(b: U.GitLabMRStatusBlock) -> dict[str, Any]:
    body = [T._text("GitLab", weight="Bolder")]
    body += [T._text(f"**!{m.mr_iid}** {m.title} · {m.state}" + (f" · pipeline {m.pipeline_status}" if m.pipeline_status else "")
                     + (f" · blocks {', '.join(m.blocks)}" if m.blocks else ""), spacing="Small") for m in b.items[:10]]
    if b.files:
        body.append(_facts([(f.path, f"+{f.additions} −{f.deletions}") for f in b.files[:15]]))
    body += [T._text(f"Pipeline {p.pipeline_id}: {p.status} ({p.ref})", isSubtle=True, spacing="Small") for p in b.pipelines[:5]]
    return T._card(body)


def _waypoint(b: U.WayPointMilestoneBlock) -> dict[str, Any]:
    body = [T._text("WayPoint" + (f" · {b.project}" if b.project else ""), weight="Bolder")]
    body.append(_facts([(i.waypoint_task_id, f"{i.title}" + (f" · {i.status}" if i.status else "")) for i in b.items[:15]]))
    return T._card(body)


def _doc(b: U.DoclingExcerptBlock, sources: list[U.DocumentSource]) -> dict[str, Any]:
    body = [T._text(b.title + (f" · rev {b.revision}" if b.revision else ""), weight="Bolder")]
    body += [T._text(f"{e.text} [{e.n}]", spacing="Small") for e in b.excerpts[:8]]
    for t in b.tables[:2]:
        body.append(T._text(t.caption or "Table", isSubtle=True))
        body.append(_facts([(r[0] if r else "", " · ".join(r[1:])) for r in t.rows[:10]]))
    if sources:
        body.append(T._text("Sources: " + "; ".join(s.title for s in sources[:6]), isSubtle=True, size="Small"))
    return T._card(body)


def card_for(block: Any, owner_oid: str = "", sources: list[U.DocumentSource] | None = None) -> dict[str, Any]:
    b = block if isinstance(block, U.Model) else _BLOCK.validate_python(block)
    if isinstance(b, U.DailyBriefBlock):
        return _brief(b)
    if isinstance(b, U.MeetingDetailBlock):
        return _meeting(b)
    if isinstance(b, U.TeamsSummaryBlock):
        return _teams(b)
    if isinstance(b, U.GitLabMRStatusBlock):
        return _gitlab(b)
    if isinstance(b, U.WayPointMilestoneBlock):
        return _waypoint(b)
    if isinstance(b, U.DoclingExcerptBlock):
        return _doc(b, sources or [])
    if isinstance(b, U.ApprovalDiffBlock):
        appr = {"approval_id": b.approval_id, "title": b.title, "tool": b.app or b.tool, "target": b.target, "summary": b.summary,
                "warnings": b.warnings, "diff": b.diff, "diff_hash": b.diff_hash, "idem_key": b.idempotency_key}
        return T.approval_card(appr, owner_oid, stage="inspected" if b.diff and b.diff_hash else "review")
    raise ValueError(f"unknown block {type(b).__name__}")


def cards_for(turn: U.TurnResponse | dict[str, Any], owner_oid: str = "") -> list[dict[str, Any]]:
    t = turn if isinstance(turn, U.TurnResponse) else U.TurnResponse.model_validate(turn)
    out = [card_for(b, owner_oid, t.sources) for b in t.ui_blocks]
    if t.answer_markdown and not out:
        out.append(T._card([T._text(t.answer_markdown[:4000])], T._app_link("/")))
    return out
