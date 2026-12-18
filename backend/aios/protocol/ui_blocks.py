"""Server-driven UI: the typed blocks every Cosmo client renders (web workspace, desktop shell, CLI/TUI, Teams).

One source of truth. The Pydantic v2 models below are exported to schemas/ui_blocks.schema.json (`export_schema()`),
and the TypeScript SDK's types are generated from that file, so every surface reads exactly the same contract.

  UIBlock      discriminated union on `type`: daily_brief | meeting_detail | teams_summary | gitlab_mr_status |
               waypoint_milestone | docling_excerpt | approval_diff
  ToolRunStrip what ran this turn: which app server, how long, and the exact permission that was missing
  DocumentSource  a document that was actually read and cited (SharePoint / WayPoint / library) - never calendar,
               Teams, approvals or memory
  TurnResponse what POST /api/turn returns
  StreamEvent  what GET /api/stream sends: workflow_alert | approval_pending | approval_committed | turn_progress

Rules the models enforce: strict (unknown fields refused), no audio / speech fields anywhere (voice is mic input only),
and labels in plain language.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0.0"
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "schemas" / "ui_blocks.schema.json"

Rsvp = Literal["Accepted", "Tentative", "Declined", "Pending", "Organizer"]


class Model(BaseModel):
    # every field is always sent, so the exported (serialization) schema marks them all required: clients narrow on `type`
    model_config = ConfigDict(extra="forbid", populate_by_name=True, json_schema_serialization_defaults_required=True)


# ---------------------------------------------------------------- shared parts

class Person(Model):
    name: str
    email: str = ""


class Attendee(Model):
    name: str
    email: str = ""
    role: Literal["required", "optional", "resource", ""] = ""
    rsvp: Rsvp = "Pending"


class MeetingSummary(Model):
    event_id: str = Field(description="Microsoft Graph event id: a follow-up reads this exact event")
    subject: str
    start: str
    end: str
    timezone: str = "UTC"
    organizer: Person
    online: bool = False
    teams_meeting: bool = False
    join_url: str = ""
    web_link: str = ""
    location: str = ""
    attendee_count: int = 0
    status: str = ""


class ApprovalSummary(Model):
    approval_id: str
    title: str
    tool: str
    app: str = ""
    target: str = ""
    status: Literal["staged", "inspected"] = "staged"
    inspected: bool = False
    expires_in_s: Optional[int] = None


class RelatedItem(Model):
    source: Literal["Teams", "Outlook email"]
    sender: str = ""
    when: str = ""
    text: str = ""
    link: str = ""


class TeamsItem(Model):
    ref: str = ""
    chat_id: str = ""
    where: str = ""
    sender: str = ""
    when: str = ""
    snippet: str = ""
    web_url: str = ""


class MRItem(Model):
    mr_iid: int
    title: str
    state: str = ""
    draft: bool = False
    author: str = ""
    source_branch: str = ""
    target_branch: str = ""
    pipeline_status: str = ""
    merge_status: str = ""
    web_url: str = ""
    blocks: list[str] = Field(default_factory=list, description="WayPoint ids this merge request's failing pipeline holds up")


class MRFile(Model):
    path: str
    additions: int = 0
    deletions: int = 0


class Pipeline(Model):
    pipeline_id: int
    status: str = ""
    ref: str = ""
    web_url: str = ""


class WayPointItem(Model):
    waypoint_task_id: str = Field(description="requirement id or change request id")
    kind: Literal["requirement", "change_request"] = "requirement"
    title: str = ""
    project: str = ""
    status: str = ""
    updated_at: str = ""


class Excerpt(Model):
    n: int
    section: str = ""
    text: str


class Table(Model):
    caption: str = ""
    columns: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)


# ---------------------------------------------------------------- blocks

class DailyBriefBlock(Model):
    type: Literal["daily_brief"] = "daily_brief"
    title: str = "Today"
    window: str = ""
    meetings: list[MeetingSummary] = Field(default_factory=list)
    pending_approvals: Optional[int] = Field(None, description="None when the approval queue was not part of this turn")
    approvals: list[ApprovalSummary] = Field(default_factory=list)
    failing_mrs: Optional[int] = Field(None, description="open merge requests with a failing pipeline; None when GitLab wasn't read")
    blocked_items: list[str] = Field(default_factory=list, description="WayPoint ids held up by those merge requests")


class MeetingDetailBlock(Model):
    type: Literal["meeting_detail"] = "meeting_detail"
    event_id: str
    subject: str
    start: str
    end: str
    timezone: str = "UTC"
    status: str = ""
    importance: str = ""
    recurrence: str = ""
    organizer: Person
    you_organized: bool = False
    your_rsvp: Rsvp = "Pending"
    attendees: list[Attendee] = Field(default_factory=list)
    join_url: str = ""
    location: str = ""
    web_link: str = ""
    agenda: list[str] = Field(default_factory=list)
    agenda_note: str = Field("", description="set when the invite has no agenda")
    attachments: list[str] = Field(default_factory=list)
    related: list[RelatedItem] = Field(default_factory=list)


class TeamsSummaryBlock(Model):
    type: Literal["teams_summary"] = "teams_summary"
    kind: Literal["messages", "mentions", "chats"] = "messages"
    window: str = ""
    total: int = 0
    items: list[TeamsItem] = Field(default_factory=list)


class GitLabMRStatusBlock(Model):
    type: Literal["gitlab_mr_status"] = "gitlab_mr_status"
    items: list[MRItem] = Field(default_factory=list)
    files: list[MRFile] = Field(default_factory=list, description="the diff's files, when one merge request was opened")
    pipelines: list[Pipeline] = Field(default_factory=list)


class WayPointMilestoneBlock(Model):
    type: Literal["waypoint_milestone"] = "waypoint_milestone"
    project: str = ""
    total: int = 0
    items: list[WayPointItem] = Field(default_factory=list)


class DoclingExcerptBlock(Model):
    type: Literal["docling_excerpt"] = "docling_excerpt"
    doc_id: str
    title: str
    revision: str = ""
    web_url: str = ""
    excerpts: list[Excerpt] = Field(default_factory=list)
    tables: list[Table] = Field(default_factory=list)


class ApprovalDiffBlock(Model):
    type: Literal["approval_diff"] = "approval_diff"
    approval_id: str
    title: str
    tool: str
    app: str = ""
    target: str = ""
    status: str = "approval_required"
    summary: list[list[str]] = Field(default_factory=list, description="[label, value] rows")
    warnings: list[str] = Field(default_factory=list)
    idempotency_key: str = ""
    diff: str = Field("", description="filled after Inspect Diff")
    diff_hash: str = ""
    steps: list[str] = Field(default_factory=lambda: ["Inspect Diff", "Approve & Commit"])


UIBlock = Annotated[Union[DailyBriefBlock, MeetingDetailBlock, TeamsSummaryBlock, GitLabMRStatusBlock, WayPointMilestoneBlock,
                          DoclingExcerptBlock, ApprovalDiffBlock], Field(discriminator="type")]


class ToolRun(Model):
    tool: str
    server: str = Field("", description="the app server that served it, e.g. mcp_calendar_mail")
    app: str = ""
    status: Literal["ok", "warn", "denied", "error"] = "ok"
    ms: float = 0
    missing_scopes: list[str] = Field(default_factory=list, description="exact Microsoft permissions this sign-in lacks")
    note: str = ""


class ToolRunStrip(Model):
    type: Literal["tool_run"] = "tool_run"
    calls: list[ToolRun] = Field(default_factory=list)
    total_ms: float = 0


class DocumentSource(Model):
    type: Literal["document_source"] = "document_source"
    doc_id: str
    title: str
    origin: Literal["sharepoint", "waypoint", "library"] = "sharepoint"
    url: str = ""
    revision: str = ""
    section: str = ""


class PendingApproval(Model):
    approval_id: str
    tool: str = ""
    title: str = ""
    steps: list[str] = Field(default_factory=lambda: ["Inspect Diff", "Approve & Commit"])


class TurnResponse(Model):
    turn_id: str
    thread_id: str
    trace_id: str = ""
    active_source: str = ""
    answer_markdown: str = ""
    tool_run: ToolRunStrip = Field(default_factory=ToolRunStrip)
    ui_blocks: list[UIBlock] = Field(default_factory=list)
    sources: list[DocumentSource] = Field(default_factory=list)
    pending_approval: Optional[PendingApproval] = None


# ---------------------------------------------------------------- live events (GET /api/stream)

class WorkflowAlert(Model):
    event: Literal["workflow_alert"] = "workflow_alert"
    id: str
    app: str = ""
    title: str
    detail: str = ""
    url: str = ""
    urgent: bool = False
    at: str = ""


class ApprovalPendingEvent(Model):
    event: Literal["approval_pending"] = "approval_pending"
    approval_id: str
    title: str = ""
    tool: str = ""
    thread_id: str = ""


class ApprovalCommittedEvent(Model):
    event: Literal["approval_committed"] = "approval_committed"
    approval_id: str
    status: Literal["committed", "rejected", "failed"] = "committed"
    title: str = ""


class TurnProgress(Model):
    event: Literal["turn_progress"] = "turn_progress"
    turn_id: str
    thread_id: str = ""
    stage: Literal["started", "tools", "done", "failed"] = "started"
    detail: str = ""


StreamEvent = Annotated[Union[WorkflowAlert, ApprovalPendingEvent, ApprovalCommittedEvent, TurnProgress],
                        Field(discriminator="event")]


class CosmoProtocol(Model):
    """Root of the exported schema: one turn response and one stream event."""
    schema_version: Literal["1.0.0"] = "1.0.0"
    turn: TurnResponse
    event: StreamEvent


BLOCK_TYPES = ("daily_brief", "meeting_detail", "teams_summary", "gitlab_mr_status", "waypoint_milestone", "docling_excerpt",
               "approval_diff")


def _drop_property_titles(node: object) -> None:
    """Property titles ("Title", "Event Id") add nothing for clients and make generators emit one alias type per field."""
    if isinstance(node, dict):
        for v in (node.get("properties") or {}).values():
            if isinstance(v, dict):
                v.pop("title", None)
        for v in node.values():
            _drop_property_titles(v)
    elif isinstance(node, list):
        for v in node:
            _drop_property_titles(v)


def schema() -> dict:
    """The response contract as clients receive it (serialization mode: every field present)."""
    s = CosmoProtocol.model_json_schema(ref_template="#/$defs/{model}", mode="serialization")
    _drop_property_titles(s)
    s["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    s["$id"] = "https://cosmo.local/schemas/ui_blocks.schema.json"
    s["title"] = "CosmoProtocol"
    return s


def export_schema(path: Path | None = None) -> Path:
    p = Path(path or SCHEMA_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(schema(), indent=2, sort_keys=True) + "\n", "utf-8")
    return p


if __name__ == "__main__":   # python -m backend.aios.protocol.ui_blocks  -> writes schemas/ui_blocks.schema.json
    print(export_schema())
