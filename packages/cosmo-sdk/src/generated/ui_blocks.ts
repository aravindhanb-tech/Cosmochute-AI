/* Generated from schemas/ui_blocks.schema.json by scripts/gen-types.mjs. Do not edit by hand:
 * change backend/aios/protocol/ui_blocks.py, run `python -m backend.aios.protocol.ui_blocks`, then `npm run gen`. */

/**
 * Root of the exported schema: one turn response and one stream event.
 */
export interface CosmoProtocol {
  event: WorkflowAlert | ApprovalPendingEvent | ApprovalCommittedEvent | TurnProgress;
  schema_version: "1.0.0";
  turn: TurnResponse;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "WorkflowAlert".
 */
export interface WorkflowAlert {
  app: string;
  at: string;
  detail: string;
  event: "workflow_alert";
  id: string;
  title: string;
  urgent: boolean;
  url: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "ApprovalPendingEvent".
 */
export interface ApprovalPendingEvent {
  approval_id: string;
  event: "approval_pending";
  thread_id: string;
  title: string;
  tool: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "ApprovalCommittedEvent".
 */
export interface ApprovalCommittedEvent {
  approval_id: string;
  event: "approval_committed";
  status: "committed" | "rejected" | "failed";
  title: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "TurnProgress".
 */
export interface TurnProgress {
  detail: string;
  event: "turn_progress";
  stage: "started" | "tools" | "done" | "failed";
  thread_id: string;
  turn_id: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "TurnResponse".
 */
export interface TurnResponse {
  active_source: string;
  answer_markdown: string;
  pending_approval: PendingApproval | null;
  sources: DocumentSource[];
  thread_id: string;
  tool_run: ToolRunStrip;
  trace_id: string;
  turn_id: string;
  ui_blocks: (
    | DailyBriefBlock
    | MeetingDetailBlock
    | TeamsSummaryBlock
    | GitLabMRStatusBlock
    | WayPointMilestoneBlock
    | DoclingExcerptBlock
    | ApprovalDiffBlock
  )[];
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "PendingApproval".
 */
export interface PendingApproval {
  approval_id: string;
  steps: string[];
  title: string;
  tool: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "DocumentSource".
 */
export interface DocumentSource {
  doc_id: string;
  origin: "sharepoint" | "waypoint" | "library";
  revision: string;
  section: string;
  title: string;
  type: "document_source";
  url: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "ToolRunStrip".
 */
export interface ToolRunStrip {
  calls: ToolRun[];
  total_ms: number;
  type: "tool_run";
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "ToolRun".
 */
export interface ToolRun {
  app: string;
  /**
   * exact Microsoft permissions this sign-in lacks
   */
  missing_scopes: string[];
  ms: number;
  note: string;
  /**
   * the app server that served it, e.g. mcp_calendar_mail
   */
  server: string;
  status: "ok" | "warn" | "denied" | "error";
  tool: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "DailyBriefBlock".
 */
export interface DailyBriefBlock {
  approvals: ApprovalSummary[];
  /**
   * WayPoint ids held up by those merge requests
   */
  blocked_items: string[];
  /**
   * open merge requests with a failing pipeline; None when GitLab wasn't read
   */
  failing_mrs: number | null;
  meetings: MeetingSummary[];
  /**
   * None when the approval queue was not part of this turn
   */
  pending_approvals: number | null;
  title: string;
  type: "daily_brief";
  window: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "ApprovalSummary".
 */
export interface ApprovalSummary {
  app: string;
  approval_id: string;
  expires_in_s: number | null;
  inspected: boolean;
  status: "staged" | "inspected";
  target: string;
  title: string;
  tool: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "MeetingSummary".
 */
export interface MeetingSummary {
  attendee_count: number;
  end: string;
  /**
   * Microsoft Graph event id: a follow-up reads this exact event
   */
  event_id: string;
  join_url: string;
  location: string;
  online: boolean;
  organizer: Person;
  start: string;
  status: string;
  subject: string;
  teams_meeting: boolean;
  timezone: string;
  web_link: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "Person".
 */
export interface Person {
  email: string;
  name: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "MeetingDetailBlock".
 */
export interface MeetingDetailBlock {
  agenda: string[];
  /**
   * set when the invite has no agenda
   */
  agenda_note: string;
  attachments: string[];
  attendees: Attendee[];
  end: string;
  event_id: string;
  importance: string;
  join_url: string;
  location: string;
  organizer: Person;
  recurrence: string;
  related: RelatedItem[];
  start: string;
  status: string;
  subject: string;
  timezone: string;
  type: "meeting_detail";
  web_link: string;
  you_organized: boolean;
  your_rsvp: "Accepted" | "Tentative" | "Declined" | "Pending" | "Organizer";
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "Attendee".
 */
export interface Attendee {
  email: string;
  name: string;
  role: "required" | "optional" | "resource" | "";
  rsvp: "Accepted" | "Tentative" | "Declined" | "Pending" | "Organizer";
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "RelatedItem".
 */
export interface RelatedItem {
  link: string;
  sender: string;
  source: "Teams" | "Outlook email";
  text: string;
  when: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "TeamsSummaryBlock".
 */
export interface TeamsSummaryBlock {
  items: TeamsItem[];
  kind: "messages" | "mentions" | "chats";
  total: number;
  type: "teams_summary";
  window: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "TeamsItem".
 */
export interface TeamsItem {
  chat_id: string;
  ref: string;
  sender: string;
  snippet: string;
  web_url: string;
  when: string;
  where: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "GitLabMRStatusBlock".
 */
export interface GitLabMRStatusBlock {
  /**
   * the diff's files, when one merge request was opened
   */
  files: MRFile[];
  items: MRItem[];
  pipelines: Pipeline[];
  type: "gitlab_mr_status";
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "MRFile".
 */
export interface MRFile {
  additions: number;
  deletions: number;
  path: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "MRItem".
 */
export interface MRItem {
  author: string;
  /**
   * WayPoint ids this merge request's failing pipeline holds up
   */
  blocks: string[];
  draft: boolean;
  merge_status: string;
  mr_iid: number;
  pipeline_status: string;
  source_branch: string;
  state: string;
  target_branch: string;
  title: string;
  web_url: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "Pipeline".
 */
export interface Pipeline {
  pipeline_id: number;
  ref: string;
  status: string;
  web_url: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "WayPointMilestoneBlock".
 */
export interface WayPointMilestoneBlock {
  items: WayPointItem[];
  project: string;
  total: number;
  type: "waypoint_milestone";
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "WayPointItem".
 */
export interface WayPointItem {
  kind: "requirement" | "change_request";
  project: string;
  status: string;
  title: string;
  updated_at: string;
  /**
   * requirement id or change request id
   */
  waypoint_task_id: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "DoclingExcerptBlock".
 */
export interface DoclingExcerptBlock {
  doc_id: string;
  excerpts: Excerpt[];
  revision: string;
  tables: Table[];
  title: string;
  type: "docling_excerpt";
  web_url: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "Excerpt".
 */
export interface Excerpt {
  n: number;
  section: string;
  text: string;
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "Table".
 */
export interface Table {
  caption: string;
  columns: string[];
  rows: string[][];
}
/**
 * This interface was referenced by `CosmoProtocol`'s JSON-Schema
 * via the `definition` "ApprovalDiffBlock".
 */
export interface ApprovalDiffBlock {
  app: string;
  approval_id: string;
  /**
   * filled after Inspect Diff
   */
  diff: string;
  diff_hash: string;
  idempotency_key: string;
  status: string;
  steps: string[];
  /**
   * [label, value] rows
   */
  summary: string[][];
  target: string;
  title: string;
  tool: string;
  type: "approval_diff";
  warnings: string[];
}
