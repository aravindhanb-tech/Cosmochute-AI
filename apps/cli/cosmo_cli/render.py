"""Terminal views of the server-driven ui_blocks (Rich). The server decides what to show; this only lays it out."""

from __future__ import annotations

from typing import Any

from rich import box
from rich.console import Group, RenderableType
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

RSVP_STYLE = {"Accepted": "green", "Organizer": "green", "Declined": "red", "Tentative": "yellow", "Pending": "dim"}
CI_STYLE = {"success": "green", "passed": "green", "failed": "red"}


def _t(s: str) -> str:
    return s[11:16] if len(s) >= 16 and s[10] == "T" else s


def _day(s: str) -> str:
    return s[:10]


def tool_run(strip: dict) -> RenderableType | None:
    calls = strip.get("calls") or []
    if not calls:
        return None
    t = Text()
    for c in calls:
        style = {"ok": "green", "warn": "yellow"}.get(c.get("status"), "red")
        t.append("● ", style=style).append(f"{c.get('app')} ", style="bold").append(f"{c.get('tool')} ", style="dim")
        t.append(f"{round(c.get('ms') or 0)} ms  ", style="dim")
        if c.get("missing_scopes"):
            t.append(f"(needs {', '.join(c['missing_scopes'])}) ", style="yellow")
    return t


def sources(items: list[dict]) -> RenderableType | None:
    """Only when the server returned Sources (it does only for documents actually read)."""
    if not items:
        return None
    t = Table(box=None, show_header=False, padding=(0, 1))
    origin = {"sharepoint": "SharePoint", "waypoint": "WayPoint"}
    for i, s in enumerate(items, 1):
        meta = " · ".join(x for x in (f"Rev {s['revision']}" if s.get("revision") else "", s.get("section", ""),
                                      origin.get(s.get("origin", ""), "Library")) if x)
        t.add_row(f"[{i}]", Text(s.get("title", ""), style="bold"), Text(meta, style="dim"))
    return Panel(t, title="Sources", title_align="left", border_style="dim", box=box.ROUNDED)


def daily_brief(b: dict) -> RenderableType:
    parts: list[RenderableType] = []
    if b.get("meetings"):
        t = Table(box=box.SIMPLE_HEAD, expand=True)
        t.add_column("Time", no_wrap=True)
        t.add_column("Meeting")
        t.add_column("Organizer")
        t.add_column("", no_wrap=True)
        for m in b["meetings"]:
            t.add_row(f"{_t(m['start'])}–{_t(m['end'])}", m["subject"], m["organizer"]["name"],
                      "Teams" if m.get("teams_meeting") else (m.get("location") or ""))
        parts.append(t)
    elif b.get("title") != "Pending approvals":
        parts.append(Text("No meetings in this window.", style="dim"))
    n = b.get("pending_approvals")
    if n is not None:
        parts.append(Text(f"{n} pending approval{'s' if n != 1 else ''}." + ("" if n else " Nothing is waiting for your review."),
                          style="bold yellow" if n else "dim"))
        for a in b.get("approvals") or []:
            parts.append(Text(f"  • {a['title']}  {a.get('target', '')}  (cosmo approvals review {a['approval_id']})"))
    return Panel(Group(*parts), title=f"{b.get('title') or 'Brief'}  {b.get('window') or ''}".strip(), title_align="left", box=box.ROUNDED)


def meeting_detail(b: dict) -> RenderableType:
    f = Table(box=None, show_header=False, padding=(0, 2, 0, 0))
    f.add_column(style="dim", no_wrap=True)
    f.add_column()
    f.add_row("Date & time", f"{_day(b['start'])} {_t(b['start'])}–{_t(b['end'])} ({b.get('timezone') or 'local'})")
    if b.get("status"):
        f.add_row("Status", b["status"])
    if b.get("recurrence"):
        f.add_row("Recurrence", b["recurrence"])
    f.add_row("Where", b.get("join_url") or b.get("location") or "No location or join link in the invite")
    org = b["organizer"]
    f.add_row("Organizer", f"{org['name']}" + (f" ({org['email']})" if org.get("email") else ""))
    f.add_row("Your response", Text(b.get("your_rsvp", ""), style=RSVP_STYLE.get(b.get("your_rsvp", ""), "")))
    people = Table(box=box.SIMPLE_HEAD, title=f"Attendees ({len(b['attendees'])})", title_justify="left")
    people.add_column("Name")
    people.add_column("Response")
    for a in b["attendees"]:
        people.add_row(a["name"] + (" (optional)" if a.get("role") == "optional" else ""), Text(a["rsvp"], style=RSVP_STYLE.get(a["rsvp"], "")))
    agenda: RenderableType = (Text("\n".join(f"• {x}" for x in b["agenda"])) if b.get("agenda")
                              else Text(b.get("agenda_note") or "No agenda or description was included in this calendar invite.", style="dim"))
    parts: list[RenderableType] = [f, people, Text("Agenda / Notes", style="bold"), agenda]
    if b.get("related"):
        parts.append(Text("Related context", style="bold"))
        for r in b["related"]:
            parts.append(Text.assemble((f"[{r['source']}] ", "cyan"), (f"{r['sender']}: ", "bold"), r["text"]))
    return Panel(Group(*parts), title=f"Meeting Details · {b['subject']}", title_align="left", box=box.ROUNDED)


def teams_summary(b: dict) -> RenderableType:
    t = Table(box=box.SIMPLE_HEAD, expand=True)
    t.add_column("From", no_wrap=True)
    t.add_column("Where")
    t.add_column("Message")
    for m in b.get("items") or []:
        t.add_row(m["sender"], m.get("where", ""), m.get("snippet", ""))
    label = {"mentions": "Mentions", "chats": "Chats"}.get(b.get("kind", ""), "Teams messages")
    return Panel(t if b.get("items") else Text("Nothing new.", style="dim"), title=f"{label} · {b.get('total', 0)}", title_align="left", box=box.ROUNDED)


def gitlab_mr_status(b: dict) -> RenderableType:
    t = Table(box=box.SIMPLE_HEAD, expand=True)
    t.add_column("MR", no_wrap=True)
    t.add_column("Title")
    t.add_column("Branches")
    t.add_column("CI", no_wrap=True)
    for m in b.get("items") or []:
        ci = m.get("pipeline_status") or ""
        t.add_row(f"!{m['mr_iid']}", m["title"] + (" (draft)" if m.get("draft") else ""), f"{m['source_branch']} → {m['target_branch']}",
                  Text(ci, style=CI_STYLE.get(ci, "yellow" if ci else "")))
    parts: list[RenderableType] = [t]
    if b.get("files"):
        ft = Table(box=None, show_header=False)
        for f in b["files"]:
            ft.add_row(f["path"], Text(f"+{f['additions']}", style="green"), Text(f"-{f['deletions']}", style="red"))
        parts += [Text("Changed files", style="bold"), ft]
    return Panel(Group(*parts), title="GitLab merge requests", title_align="left", box=box.ROUNDED)


def waypoint_milestone(b: dict) -> RenderableType:
    t = Table(box=box.SIMPLE_HEAD, expand=True)
    t.add_column("ID", no_wrap=True)
    t.add_column("Title")
    t.add_column("Kind")
    t.add_column("Status")
    for w in b.get("items") or []:
        t.add_row(w["waypoint_task_id"], w["title"], "Change request" if w["kind"] == "change_request" else "Requirement", w.get("status", ""))
    return Panel(t, title=f"WayPoint{(' · ' + b['project']) if b.get('project') else ''}", title_align="left", box=box.ROUNDED)


def docling_excerpt(b: dict) -> RenderableType:
    parts: list[RenderableType] = []
    for x in b.get("excerpts") or []:
        parts.append(Text.assemble((f"[{x['n']}] ", "bold"), x["text"], (f"  ({x['section']})" if x.get("section") else "", "dim")))
    for tb in b.get("tables") or []:
        t = Table(box=box.SIMPLE_HEAD, title=tb.get("caption") or None)
        for c in tb["columns"]:
            t.add_column(c)
        for r in tb["rows"]:
            t.add_row(*r)
        parts.append(t)
    rev = f" · Rev {b['revision']}" if b.get("revision") else ""
    return Panel(Group(*parts), title=f"{b['title']}{rev}", title_align="left", box=box.ROUNDED)


def approval_diff(b: dict, with_diff: bool = False) -> RenderableType:
    f = Table(box=None, show_header=False, padding=(0, 2, 0, 0))
    f.add_column(style="dim", no_wrap=True)
    f.add_column()
    if b.get("target"):
        f.add_row("Target", b["target"])
    for k, v in b.get("summary") or []:
        f.add_row(k, v)
    parts: list[RenderableType] = [f]
    for w in b.get("warnings") or []:
        parts.append(Text(f"! {w}", style="yellow"))
    if with_diff:
        parts.append(Syntax(b.get("diff") or "(no textual diff for this change)", "diff", word_wrap=True, background_color="default"))
        if b.get("diff_hash"):
            parts.append(Text(f"Change fingerprint {b['diff_hash'][:12]}", style="dim"))
    else:
        parts.append(Text(f"Waiting for your review: cosmo approvals review {b['approval_id']}", style="yellow"))
    return Panel(Group(*parts), title=f"Needs your approval · {b.get('title', '')}", title_align="left", border_style="yellow", box=box.ROUNDED)


BLOCKS = {"daily_brief": daily_brief, "meeting_detail": meeting_detail, "teams_summary": teams_summary,
          "gitlab_mr_status": gitlab_mr_status, "waypoint_milestone": waypoint_milestone,
          "docling_excerpt": docling_excerpt, "approval_diff": approval_diff}


def block(b: dict) -> RenderableType:
    fn = BLOCKS.get(b.get("type", ""))
    return fn(b) if fn else Text(f"(an answer part this version of cosmo can't show: {b.get('type')})", style="dim")


def turn(t: dict[str, Any], show_tools: bool = True) -> Group:
    out: list[RenderableType] = []
    if show_tools and (tr := tool_run(t.get("tool_run") or {})):
        out.append(tr)
    if t.get("ui_blocks"):
        out += [block(b) for b in t["ui_blocks"]]
    else:
        out.append(Markdown(t.get("answer_markdown") or "Done."))
    if (src := sources(t.get("sources") or [])):
        out.append(src)
    return Group(*out)
