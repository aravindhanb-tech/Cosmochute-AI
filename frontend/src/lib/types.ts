export interface RoleUser {
  user_id: string;
  handle?: string;
  email?: string;
  passcode?: string;
  name: string;
  role: string;
  team_space: string;
  team_space_label: string;
  primary_interface: string;
  entra_role: string;
  waypoint_role: string;
  groups: string[];
  can_approve_stages: string[];
  is_primary_role?: boolean;
}

export interface RoleCredential {
  user_id: string;
  email: string;
  passcode: string;
  role: string;
  team_space: string;
  team_space_label: string;
  primary_interface: string;
  entra_role: string;
  waypoint_role: string;
  groups: string[];
}

export interface ProcedureStep {
  tool: string;
  op: string;
}

export interface ProcedureNode {
  proc_id: string;
  title: string;
  intent_pattern: string;
  keywords: string[];
  preconditions: string[];
  steps: ProcedureStep[];
  postconditions: string[];
  schema_hash: string;
  owner_role: string;
  access_group: string;
  hit_count: number;
  success_count: number;
  pruned_hub: boolean;
}

export interface ProcedureEdge {
  from: string;
  to: string;
  condition: string;
  weight: number;
  pruned: boolean;
}

export interface ProceduralTrace {
  trace_id: string;
  role_space: string;
  intent: string;
  preconditions: string[];
  scrubbed_steps: ProcedureStep[];
  postconditions: string[];
  schema_hash: string;
  result_ok: boolean;
  zero_llm_replay: boolean;
  tokens_used: number;
  tool_calls: number;
  latency_ms: number;
  created_at: string;
}

export interface GraphSnapshot {
  nodes: ProcedureNode[];
  edges: ProcedureEdge[];
  traces: ProceduralTrace[];
  stats: {
    active_procedures: number;
    pruned_hub_artifacts: number;
    active_edges: number;
    pruned_edges: number;
    total_traces: number;
  };
}

export interface ToolStep {
  id: string;
  tool: string;
  label: string;
  detail: string;
  status: "ok" | "warn" | "deny" | "replay";
  duration_ms: number;
  source_ref?: string | null;
}

export interface SourceCardRef {
  cite: string;
  label: string;
  kind: string;
  url?: string;
  revision?: string;
  section?: string;
  tool_id?: string;
  tool_name?: string;
  owner?: string;
  changed_by?: string;
  approved_by?: string;
}

export interface TrackedParameter {
  param_id: string;
  name: string;
  subsystem: string;
  baseline_value: number;
  current_value: number;
  limit_value: number;
  unit: string;
  source_ref: string;
  status: string;
  access_group: string;
  updated_at: string;
}

export interface DocumentInspectResult {
  allowed: boolean;
  resource?: string;
  reason?: string;
  fallback_owner?: string;
  kind?: string;
  doc_id?: string;
  title?: string;
  revision?: string;
  status?: string;
  release_date?: string;
  access_group?: string;
  released_by?: string;
  updated_by?: string;
  tool_name?: string;
  highlighted_excerpt?: string;
  highlight_terms?: string[];
  passages?: { section: string; label: string; text: string }[];
  /** Plain-code summary: sentences taken from the document itself, in reading order. */
  summary?: string[];
  /** Section headings found in the document (contents-page leaders and page numbers removed). */
  sections?: string[];
  conflicts?: TrackedParameter[];
  related_cr?: WaypointCR | null;
  related_approval?: ApprovalDoc | null;
  preview?: {
    allowed: boolean;
    mode: "pdf_native" | "graph_iframe" | "parsed_excerpt";
    doc_id: string;
    file_url?: string;
    /** Short-lived Graph preview URL for live SharePoint files (no token reaches the browser). */
    embed_url?: string | null;
    sharepoint_web_url?: string;
  };
  /** Digital-thread links found in a live Microsoft 365 source (WayPoint CRs, GitHub PRs/issues). */
  thread_links?: { tool: "waypoint" | "github"; id: string; title: string; status: string; matched: string; url?: string; cite?: string; kind?: string }[];
  thread_ids?: string[];
  source_ref?: string;
}

export interface BedrockGatewayStatus {
  gateway_mode: string;
  active_provider: string;
  aws_region: string;
  bedrock_model_id: string;
  supported_models: string[];
  zero_data_retention: boolean;
  policy_gate_enforced: boolean;
  pointer_budget_tokens: number;
}

export interface WaypointProject {
  project_id: string;
  name: string;
  owner_id: string;
  access_group: string;
  description?: string;
}

export interface ProductTreeNode {
  node_id: string;
  parent_id: string | null;
  project_id: string;
  name: string;
  node_level: string;
  owner_role: string;
  access_group: string;
  links?: { section: string; label: string }[];
}

export interface WaypointRequirement {
  req_id: string;
  project_id?: string;
  product_id?: string;
  title: string;
  shall_statement?: string;
  req_type?: string;
  subsystem: string;
  verification_methods?: string[];
  verification_status?: string;
  compliance_status?: string;
  baseline_mass_g?: number;
  max_mass_g?: number;
  min_thermal_margin_c?: number;
  current_thermal_margin_c?: number;
  status: string;
  revision: string;
  access_group: string;
  linked_doc?: string;
  owner_role?: string;
  comments?: { by: string; at: string; text: string }[];
}

export interface WaypointInterface {
  icd_id: string;
  project_id: string;
  from_node_id: string;
  to_node_id: string;
  interface_type: string;
  status: string;
  maturity_rating: string;
  criticality_rating: string;
  diagram_filename?: string;
  access_group: string;
}

export interface WaypointAllocations {
  waypoint_role: "admin" | "se_lead" | "engineer" | "viewer" | string;
  can_write_crn: boolean;
  owned_nodes: ProductTreeNode[];
  created_crns: WaypointCR[];
}

export interface WaypointCR {
  cr_id: string;
  crn_number?: number;
  crn_label?: string;
  project_id?: string;
  change_type?: "deviation" | "waiver" | string;
  title: string;
  req_id: string;
  reason?: string;
  artifact: string;
  status: string;
  staged_by: string;
  inspected_by?: string | null;
  inspected_at?: string | null;
  approved_by?: string | null;
  created_at: string;
  committed_at?: string | null;
  comment?: string;
  diff: {
    field: string;
    baseline: string;
    proposed: string;
    delta_summary: string;
  };
  physics_checks: {
    schema_ok: boolean;
    unit_margin_ok: boolean;
    mass_drift_g?: number;
    thermal_gap_c?: number;
    notes: string;
  };
  access_group: string;
}

export interface ApprovalStage {
  name: string;
  approver: string;
  decision?: string | null;
  by?: string;
  at?: string;
  comment?: string;
}

export interface ApprovalDoc {
  id: string;
  doc_id: string;
  revision: string;
  title: string;
  data_class: string;
  file: string;
  submitted_by: string;
  submitted: string;
  status: string;
  stage: number;
  inspected_stages?: string[];
  stages: ApprovalStage[];
  summary: string[];
  replaces?: string | null;
}

export interface WorkflowNode {
  id: string;
  toolId: string;
  kind: string;
  action: string;
  title: string;
  subtitle: string;
  config: Record<string, unknown>;
  x: number;
  y: number;
  inputs: string[];
  outputs: string[];
}

export interface WorkflowEdge {
  id: string;
  from: string;
  to: string;
  label?: string;
}

export interface WorkflowRecord {
  workflow_id: string;
  owner_id: string;
  name: string;
  description: string;
  trigger_mode: string;
  active: boolean;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  last_run_at?: string | null;
  last_status?: string;
  created_at: string;
  updated_at: string;
}

export interface DraftActionCard {
  draft_id: string;
  title: string;
  target: string;
  summary: string;
  status: string;
  approval_channel: string;
}

export interface ArtifactMatrixCell {
  text: string;
  tone?: "ok" | "warn" | "bad" | "neutral";
}

export interface ArtifactSpec {
  artifact_id: string;
  title: string;
  subtitle: string;
  kind: "matrix" | "table";
  columns: string[];
  rows: {
    label: string;
    cells: ArtifactMatrixCell[];
  }[];
  summary_note?: string;
}

export interface GateApproval {
  approval_id: string;
  tool: string;
  tier: "WRITE";
  status: "staged" | "inspected" | "committed" | "rejected" | "expired" | "failed" | "blocked";
  idem_key: string;
  title?: string;
  target?: string;
  summary?: [string, string][];
  warnings?: string[];
  blocked?: string | null;
  expires_in: number;
  diff?: string;
  diff_hash?: string;
  editable?: Record<string, string>;
  result?: Record<string, unknown>;
}

export interface OsAction {
  tool: string;
  tier: "READ" | "DRAFT" | "WRITE";
  principal: string;
  status: string;
  summary: string;
  approval?: GateApproval | null;
  draft?: Record<string, unknown> | null;
}

export type StudioType = "docs" | "slides" | "dashboard" | "web";

export interface StudioSpec {
  title: string;
  sections?: { heading: string; body: string }[];
  slides?: { title: string; bullets: string[] }[];
  tiles?: { label: string; value: string | number }[];
  table?: { columns: string[]; rows: (string | number)[][] };
  blocks?: { kind: "heading" | "text" | "list" | "table"; text?: string; items?: string[] }[];
}

export interface StudioArtifact {
  artifact_id: string;
  type: StudioType;
  title: string;
  version: number;
  current_version: number;
  spec: StudioSpec;
  changes: { op: string; path: string; value?: unknown }[];
  author: string;
  note: string;
  versions: { version: number; author: string; note: string; created_at: string }[];
  updated_at: string;
}

export interface TurnEnvelopeOut {
  thread_id?: string;
  modalities_in: string[];
  target_language?: string;
  studio_artifact?: { type: StudioType; artifact_id: string; version: number; title: string } | null;
  delegated_subtasks: { agent: string; task: string; status: string }[];
  pending_approval?: { approval_id: string; tool: string; title: string; steps: string[] } | null;
}

export interface AskResponse {
  os_action?: OsAction | null;
  route?: string;
  input_mode?: string;
  agent_trace?: { planner?: string; steps?: unknown[]; memory?: { recall_id?: string; replayed?: boolean } | null };
  type: "text" | "approvals" | "blocked_fallback" | "workflow" | "draft_action";
  special_state?: "dont_know" | "access_restricted" | "draft_action";
  topic_owner?: string;
  data_mode?: string;
  data_class?: string;
  citation_verified?: boolean;
  answer: string;
  sources: string[];
  source_cards?: SourceCardRef[];
  artifact?: ArtifactSpec | null;
  studio_artifact?: StudioArtifact | null;
  envelope?: TurnEnvelopeOut;
  translation?: { language: string; status: "translated" | "unavailable" | "not_needed"; from?: string };
  draft?: DraftActionCard;
  workflow?: WorkflowRecord;
  mode: string;
  recall_ms: number;
  tier_hit: string;
  zero_llm_replay: boolean;
  tokens_used: number;
  tool_calls: number;
  chained_plan: ProcedureNode[];
  pointer_tokens?: number;
  fallback_owner?: string;
  items?: ApprovalDoc[];
  waypoint_crs?: WaypointCR[];
  stepfn_trace?: Record<string, unknown>[];
  tool_steps?: ToolStep[];
}

export interface ChatAttachment {
  name: string;
  mime: string;
  size: number;
  data?: string;
  previewUrl?: string;
}

export interface ChatMessage {
  who: "me" | "bot";
  text?: string;
  sender_name?: string;
  mentions?: string[];
  tool_scope?: string;
  attachments?: ChatAttachment[];
  res?: AskResponse;
  feedback?: "up" | "down";
}

export interface ToolConnection {
  tool_id: "m365" | "teams" | "waypoint" | "github" | string;
  name: string;
  subtitle: string;
  description: string;
  scopes: string[];
  options?: string[];
  connected: boolean;
  builtin?: boolean;
  live_env_configured?: boolean;
  endpoint_url?: string;
  auth_mode?: string;
  account_email: string;
  entra_role: string;
  connected_at?: string | null;
  summary: Record<string, string | number>;
}

export interface ChatSession {
  session_id: string;
  user_id: string;
  title: string;
  pinned: boolean;
  messages: ChatMessage[];
  created_at: string;
  updated_at: string;
}

export interface WaypointMilestone {
  milestone_id: string;
  title: string;
  due_date: string;
  owner_role: string;
  status: string;
  linked_reqs: string[];
  summary: string;
}

export interface TeamsCard {
  card_id: string;
  team_space: string;
  target_role: string;
  access_group: string;
  title: string;
  summary: string;
  created_at: string;
  status: string;
}

export interface RegisterRow {
  doc_id: string;
  title: string;
  revision: string;
  status: string;
  release_date: string;
  access_group: string;
  file: string;
  released_by?: string;
  released_by_handle?: string;
  released_by_email?: string;
  updated_by?: string;
  updated_at?: string;
}

export interface TeamMember {
  user_id: string;
  handle: string;
  email: string;
  name: string;
  role: string;
  team_space: string;
  team_space_label: string;
  entra_role: string;
  waypoint_role: string;
  groups: string[];
}

/** Live GitHub data, always fetched from the connected account (no sample data). */
export interface GitHubList<T> {
  configured: boolean;
  repo: string | null;
  error: string | null;
  items: T[];
  source?: string;
}

export interface GitHubPull {
  number: number;
  title: string;
  state: "open" | "closed" | "merged" | string;
  draft: boolean;
  author: string | null;
  head_ref: string | null;
  head_sha: string | null;
  base_ref: string | null;
  body: string;
  labels: string[];
  requested_reviewers: string[];
  created_at: string | null;
  updated_at: string | null;
  merged_at: string | null;
  html_url: string | null;
}

export interface GitHubIssue {
  number: number;
  title: string;
  state: string;
  author: string | null;
  body: string;
  labels: string[];
  assignees: string[];
  comments: number;
  created_at: string | null;
  updated_at: string | null;
  html_url: string | null;
}

export interface GitHubRun {
  id: number;
  name: string | null;
  title: string | null;
  workflow_path: string | null;
  event: string | null;
  status: string | null;
  conclusion: string | null;
  branch: string | null;
  head_sha: string | null;
  run_number: number | null;
  actor: string | null;
  created_at: string | null;
  updated_at: string | null;
  html_url: string | null;
}

export interface GitHubActivity {
  id: string;
  kind: string | null;
  title: string | null;
  actor?: string | null;
  reason?: string | null;
  unread?: boolean;
  updated_at: string | null;
}

export interface GitHubCodeOwner {
  pattern: string;
  owners: string[];
}

export interface GitHubCheck {
  name: string;
  ok: boolean;
  detail: string;
  owners?: string[];
}

export interface GitHubPrCheckResult {
  number: number;
  head_sha: string;
  state: "success" | "failure";
  description: string;
  checks: GitHubCheck[];
  status_posted: { ok: boolean; error: string | null } | null;
  html_url: string | null;
}

export interface GitHubData {
  pulls: GitHubList<GitHubPull>;
  issues: GitHubList<GitHubIssue>;
  runs: GitHubList<GitHubRun>;
  activity: GitHubList<GitHubActivity>;
  codeowners: GitHubList<GitHubCodeOwner>;
}

export const emptyGitHubList = <T,>(error: string | null = null): GitHubList<T> => ({
  configured: false,
  repo: null,
  error,
  items: [],
});

export const emptyGitHubData = (): GitHubData => ({
  pulls: emptyGitHubList<GitHubPull>(),
  issues: emptyGitHubList<GitHubIssue>(),
  runs: emptyGitHubList<GitHubRun>(),
  activity: emptyGitHubList<GitHubActivity>(),
  codeowners: emptyGitHubList<GitHubCodeOwner>(),
});

export interface EventLog {
  time: string;
  channel: string;
  text: string;
}

export interface AuditEntry {
  seq: number;
  created_at: string;
  actor_id: string;
  team_space: string;
  action: string;
  resource: string;
  decision: string;
  detail: string;
  entry_hash: string;
}

export interface BenchmarkRun {
  run_id: string;
  created_at: string;
  cold_tokens: number;
  warm_tokens: number;
  token_savings_pct: number;
  cold_tool_calls: number;
  warm_tool_calls: number;
  tool_savings_pct: number;
  zero_llm_replay_pct: number;
  plan_accuracy_pct: number;
  rbac_exposure_count: number;
  audit_coverage_pct: number;
  audit_chain_verified?: boolean;
  details: {
    routine_checks: { role: string; query: string; zero_llm: boolean; recall_ms: number; tier: string }[];
    cad_drift_check: Record<string, unknown>;
    rbac_probes: { role: string; query: string; leaked: string[]; mode: string }[];
    recall_tier: string;
    recall_ms: number;
  };
}

export interface DualMemorySnapshot {
  backend_driver: string;
  durable_facts: {
    requirements_count: number;
    released_requirements_count: number;
    documents: RegisterRow[];
    sops: { fact_id: string; title: string; access_group: string; status: string; revision: string; category: string; text: string }[];
    quarantined_injections: { doc_id: string; revision: string; section: string; text: string }[];
    tracked_parameters: TrackedParameter[];
  };
  live_context: {
    waypoint_milestones: WaypointMilestone[];
    waypoint_requirements: Record<string, unknown>[];
    waypoint_change_requests: WaypointCR[];
    pending_sharepoint_approvals: ApprovalDoc[];
    github: {
      configured: boolean;
      repo: string | null;
      error: string | null;
      open_pulls: GitHubPull[];
      open_issues: GitHubIssue[];
    };
    live_events: Record<string, unknown>[];
  };
}

export interface CalendarMeeting {
  meeting_id: string;
  time: string;
  day_scope?: string;
  title: string;
  platform: string;
  organizer: string;
  prep_note: string;
  prep_prompt: string;
  booked_by?: string;
  auto_prepared?: boolean;
}

export interface BriefActionItem {
  id: string;
  tool_id: string;
  tool_name: string;
  severity: "warn" | "ok" | "bad" | string;
  title: string;
  detail: string;
  action_label: string;
  action_url?: string;
  chat_prompt: string;
}

export interface CompletedAutoTask {
  id: string;
  tool_id: string;
  title: string;
  detail: string;
  badge: string;
  chat_prompt: string;
}

export interface MorningBrief {
  greeting: string;
  schedule_mode?: string;
  generated_at: string;
  summary: string;
  connected_count: number;
  meetings: CalendarMeeting[];
  action_items: BriefActionItem[];
  completed_tasks?: CompletedAutoTask[];
  teams_highlights: TeamsCard[];
  milestones: WaypointMilestone[];
  auto_runs: { workflow_id: string; name: string; summary: string }[];
  active_automations: number;
  memory_stats?: {
    token_savings_pct: number;
    cost_saved_usd: number;
    target_met: boolean;
    dead_ends_removed: number;
    composed_skills_count: number;
    traces_count: number;
  };
}

export interface LayerSessionTrace {
  trace_id: string;
  actor_id: string;
  role_space: string;
  prompt: string;
  raw_calls: { tool: string; command: string; files_read: string[]; result: string; status: string; duration_ms: number }[];
  synthesized_steps: { tool: string; op: string; command: string; files_read: string[]; duration_ms: number }[];
  dead_ends_removed: number;
  composed_skill_id: string;
  retrieval_tier: string;
  cold_tokens_est: number;
  warm_tokens_used: number;
  token_savings_pct: number;
  cost_saved_usd: number;
  bedrock_provider: string;
  harness_mode?: string;
  pointer_tokens?: number;
  cold_tool_calls?: number;
  warm_tool_calls?: number;
  recovered_from_miss?: boolean;
  shared_from_role?: string;
  created_at: string;
}

export interface FourLayerSnapshot {
  layer1_traces: {
    name: string;
    subtitle: string;
    session_count: number;
    raw_tool_calls_total: number;
    sessions: LayerSessionTrace[];
  };
  layer2_synthesis: {
    name: string;
    subtitle: string;
    synthesized_workflows: number;
    synthesized_steps_total: number;
    dead_ends_removed_total: number;
  };
  layer3_graph: {
    name: string;
    subtitle: string;
    active_nodes: number;
    active_edges: number;
    pruned_hub_artifacts: number;
    composed_skills: {
      skill_id: string;
      shared_prefix: string;
      workflow_ids: string[];
      composed_path: string;
      reuse_count: number;
    }[];
  };
  layer4_retrieval: {
    name: string;
    subtitle: string;
    bedrock_model: string;
    cold_tokens_total: number;
    warm_tokens_total: number;
    tokens_saved_total: number;
    token_savings_pct: number;
    cost_saved_usd: number;
    target_pct: number;
    target_met: boolean;
  };
  gstack_hooks?: {
    pre_prompt_endpoint: string;
    session_end_endpoint: string;
    full_skill_baseline_tokens: number;
    avg_pointer_tokens: number;
    pointer_compression_pct: number;
    extract_runs: number;
  };
  quartermaster_harness?: {
    cold_tool_calls_avg: number;
    warm_tool_calls_avg: number;
    tool_call_reduction_pct: number;
    recovery_from_miss_count: number;
    pass_rate_with_memory_pct: number;
    baseline_pass_rate_no_memory_pct: number;
    multiplayer_cross_role_shares: number;
  };
}

export interface TeamsMessage {
  msg_id: string;
  channel: string;
  team_space: string;
  access_group: string;
  sender_id: string;
  sender_name: string;
  sender_email: string;
  sender_handle: string;
  text: string;
  reply_by_ai?: string;
  mentions?: string[];
  timestamp: string;
}

export interface ToolHistoryItem {
  id: string;
  tool_id: string;
  kind: string;
  target: string;
  detail: string;
  status: string;
  timestamp: string;
  actor_email: string;
}



/** /api/aios/tools/live: real tool availability from the live token, plus the hash-chained execution log. */
export interface LiveToolsStatus {
  identity: Record<string, unknown>;
  scopes: string[] | null;
  scope_source: string;
  connectors: Record<string, { state: string; detail: string }>;
  tools: {
    name: string;
    tier: "READ" | "DRAFT" | "WRITE";
    source: string;
    description: string;
    state: string;
    missing?: { part: string; permission: string }[];
    detail?: string;
    label?: string;
  }[];
  activity: { at: string; kind: string; tool: string; label?: string; summary?: string; decision: string; detail: string; hash: string }[];
}
