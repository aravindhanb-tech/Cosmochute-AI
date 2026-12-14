"use client";
import { useState } from "react";
import { fileHref } from "@/lib/api";
import type {
  ApprovalDoc,
  CalendarMeeting,
  GitIssue,
  MergeRequest,
  ProductTreeNode,
  RegisterRow,
  RepoData,
  RoleUser,
  TeamsCard,
  TeamsMessage,
  ToolConnection,
  ToolHistoryItem,
  TrackedParameter,
  WaypointAllocations,
  WaypointCR,
  WaypointInterface,
  WaypointMilestone,
  WaypointProject,
  WaypointRequirement,
} from "@/lib/types";
import { ToolAppIcon } from "./AppIcons";

const TOOL_SPACE_NAMES: Record<string, string> = {
  m365: "Microsoft 365 Space",
  teams: "Microsoft Teams Space",
  waypoint: "WayPoint Space",
  gitlab: "GitLab Space",
};

function isBySignedInUser(actor: RoleUser, ...vals: (string | null | undefined)[]): boolean {
  const keys = [actor.user_id, actor.handle || "", actor.email || "", actor.role, actor.name]
    .map((x) => x.trim().toLowerCase())
    .filter((x) => x.length >= 3);
  return vals.some((v) => {
    const low = (v || "").toLowerCase();
    return low.length > 0 && keys.some((k) => low.includes(k));
  });
}

function approversLabel(stages: ApprovalDoc["stages"]): string {
  const decided = stages
    .filter((s) => s.by || s.decision)
    .map((s) => `${s.name}: ${s.by || s.approver} (${s.decision || "Pending"})`);
  if (decided.length > 0) return decided.join(" · ");
  return stages.map((s) => `${s.name} (${s.approver})`).join(" → ");
}

function ToolHistoryTable({ items, emptyText }: { items: ToolHistoryItem[]; emptyText: string }) {
  if (items.length === 0) {
    return <div className="muted" style={{ fontSize: 12.5, padding: "12px 0" }}>{emptyText}</div>;
  }
  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th>Time</th>
            <th>Action</th>
            <th>Target</th>
            <th>Details</th>
            <th>Account</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {items.map((h) => (
            <tr key={h.id}>
              <td className="muted mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{h.timestamp}</td>
              <td><span className="badge">{h.kind}</span></td>
              <td className="mono" style={{ fontSize: 11.5 }}>{h.target}</td>
              <td style={{ fontSize: 12 }}>{h.detail}</td>
              <td className="muted mono" style={{ fontSize: 11 }}>{h.actor_email}</td>
              <td>
                <span className={`badge ${h.status === "DENY" || h.status === "Flagged" ? "bad" : "ok"}`}>
                  {h.status}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ConnectedAppsView({
  actor,
  tools,
  selectedTool,
  viewMode = "hub",
  onSelectTool,
  onViewModeChange,
  meetings,
  waypointProjects = [],
  productTree = [],
  waypointReqs = [],
  waypointInterfaces = [],
  waypointAllocations = null,
  crs,
  docs,
  teamsCards,
  teamsMessages = [],
  registerRows,
  mrs,
  issues,
  repoData = { files: {}, codeowners: [] },
  toolHistory = [],
}: {
  actor: RoleUser;
  tools: ToolConnection[];
  selectedTool: string;
  viewMode?: "hub" | "app";
  onSelectTool: (id: string) => void;
  onViewModeChange?: (mode: "hub" | "app") => void;
  onToggleConnect?: (toolId: string, nextConnected: boolean) => Promise<void>;
  onAskToolInChat?: (toolId: string, prompt?: string) => void;
  meetings: CalendarMeeting[];
  milestones?: WaypointMilestone[];
  waypointProjects?: WaypointProject[];
  productTree?: ProductTreeNode[];
  waypointReqs?: WaypointRequirement[];
  waypointInterfaces?: WaypointInterface[];
  waypointAllocations?: WaypointAllocations | null;
  crs: WaypointCR[];
  docs: ApprovalDoc[];
  parameters?: TrackedParameter[];
  teamsCards: TeamsCard[];
  teamsMessages?: TeamsMessage[];
  registerRows: RegisterRow[];
  mrs: MergeRequest[];
  issues: GitIssue[];
  repoData?: RepoData;
  toolHistory?: ToolHistoryItem[];
  onRefresh?: () => void;
}) {
  const [m365Tab, setM365Tab] = useState<"all" | "released" | "approvals" | "history">("all");
  const [teamsTab, setTeamsTab] = useState<"all" | "chats" | "meetings" | "cards" | "history">("all");
  const [wpTab, setWpTab] = useState<"requirements" | "crns" | "tree" | "interfaces" | "history">("requirements");
  const [glTab, setGlTab] = useState<"work" | "repos" | "history">("work");
  const [cardFilters, setCardFilters] = useState<Record<string, string>>({
    m365: "all",
    teams: "all",
    waypoint: "all",
    gitlab: "all",
  });

  const coreTools = tools.filter((t) => t.builtin !== false);
  const activeTool = coreTools.find((t) => t.tool_id === selectedTool) || coreTools[0];
  const connectedCount = coreTools.filter((t) => t.connected).length;

  const historyFor = (toolId: string) =>
    toolHistory.filter((h) => h.tool_id === toolId || h.tool_id === "all");

  function toolFilters(toolId: string): { id: string; label: string }[] {
    const hasRestricted = actor.groups?.includes("restricted");
    if (toolId === "m365") {
      return [
        { id: "all", label: "All" },
        { id: "released", label: "Released" },
        { id: "revisions", label: "Revisions" },
        { id: "approvals", label: "Approvals" },
        ...(hasRestricted ? [{ id: "restricted", label: "Restricted" }] : []),
        { id: "general", label: "General" },
      ];
    }
    if (toolId === "teams") {
      return [
        { id: "all", label: "All" },
        { id: "chats", label: "Channel Chats" },
        { id: "meetings", label: "Meetings" },
        { id: "cards", label: "Cards" },
      ];
    }
    if (toolId === "waypoint") {
      return [
        { id: "all", label: "All" },
        { id: "crs", label: "CRNs" },
        { id: "requirements", label: "Requirements" },
        { id: "tree", label: "Product Tree" },
        { id: "interfaces", label: "Interfaces" },
      ];
    }
    if (toolId === "gitlab") {
      return [
        { id: "all", label: "All" },
        { id: "mrs", label: "Merge Requests" },
        { id: "issues", label: "Issues" },
        { id: "repos", label: "Files" },
      ];
    }
    return [{ id: "all", label: "All" }];
  }

  function toolBriefRows(
    toolId: string,
    filterId: string
  ): {
    summary: string;
    items: { id: string; title: string; meta: string; status: string; tone: "ok" | "warn" | "bad" | "neutral" }[];
  } {
    if (toolId === "m365") {
      const pendingList = docs.filter((d) => d.status !== "Approved" && d.status !== "Rejected");
      const allApprovalItems = docs.map((d) => ({
        id: `app-${d.id}`,
        group: d.data_class || "general",
        title: `${d.doc_id} Rev ${d.revision} · ${d.title}`,
        meta: `Submitted by ${d.submitted_by} · ${d.submitted}`,
        status: d.status,
        tone: (d.status === "Approved" ? "ok" : d.status === "Rejected" ? "bad" : "warn") as "ok" | "warn" | "bad",
      }));
      const allRegItems = registerRows.map((r) => ({
        id: `reg-${r.doc_id}-${r.revision}`,
        group: r.access_group || "general",
        title: `${r.doc_id} Rev ${r.revision} · ${r.title}`,
        meta: `Released by ${r.released_by || "Engineering Lead"} · ${r.release_date}`,
        status: r.status,
        tone: "ok" as const,
      }));
      const revItems = [
        ...registerRows.map((r) => ({
          id: `rev-${r.doc_id}-${r.revision}`,
          group: r.access_group || "general",
          title: `${r.doc_id} · Rev ${r.revision} (${r.access_group})`,
          meta: r.updated_by && r.updated_by !== r.released_by
            ? `Updated by ${r.updated_by} · Released by ${r.released_by}`
            : `Released by ${r.released_by || "Engineering Lead"} · ${r.release_date}`,
          status: `Rev ${r.revision}`,
          tone: "ok" as const,
        })),
        ...docs.map((d) => ({
          id: `drev-${d.id}`,
          group: d.data_class || "general",
          title: `${d.doc_id} · Draft Rev ${d.revision}`,
          meta: `Submitted by ${d.submitted_by}`,
          status: d.status,
          tone: "warn" as const,
        })),
      ];

      let items = [...allApprovalItems, ...allRegItems];
      if (filterId === "released") items = allRegItems;
      else if (filterId === "revisions") items = revItems;
      else if (filterId === "approvals") items = allApprovalItems;
      else if (filterId === "restricted") items = items.filter((x) => x.group === "restricted");
      else if (filterId === "general") items = items.filter((x) => x.group === "general");

      return {
        summary: `${registerRows.length} doc(s) · ${pendingList.length} pending`,
        items,
      };
    }

    if (toolId === "teams") {
      const chatItems = teamsMessages.map((m) => ({
        id: m.msg_id,
        title: `${m.channel} · ${m.sender_handle}: ${m.text}`,
        meta: `${m.sender_name} · ${m.timestamp}`,
        status: m.reply_by_ai ? "AI Replied" : "Channel Chat",
        tone: (m.reply_by_ai ? "ok" : "neutral") as "ok" | "neutral",
      }));
      const mItems = meetings.map((m) => ({
        id: m.meeting_id,
        title: m.title,
        meta: `Organizer: ${m.organizer} · ${m.platform}`,
        status: m.time,
        tone: "ok" as const,
      }));
      const cItems = teamsCards.map((c) => ({
        id: c.card_id,
        title: c.title.replace(/^Automation:\s*/i, ""),
        meta: `Target: ${c.target_role} · ${c.created_at}`,
        status: c.status,
        tone: "neutral" as const,
      }));
      let items = [...chatItems, ...mItems, ...cItems];
      if (filterId === "chats") items = chatItems;
      else if (filterId === "meetings") items = mItems;
      else if (filterId === "cards") items = cItems;
      return {
        summary: `${teamsMessages.length} chat(s) · ${meetings.length} call(s) · ${teamsCards.length} card(s)`,
        items,
      };
    }

    if (toolId === "waypoint") {
      const crItems = crs.map((cr) => ({
        id: cr.cr_id,
        title: `${cr.crn_label || cr.cr_id} (${(cr.change_type || "deviation").toUpperCase()}) · ${cr.req_id}`,
        meta: cr.reason || cr.diff.delta_summary || cr.title,
        status: cr.status,
        tone: (cr.status === "Committed" || cr.status === "Submitted" ? "ok" : cr.status === "Rejected" ? "bad" : "warn") as "ok" | "warn" | "bad",
      }));
      const reqItems = waypointReqs.map((r) => ({
        id: r.req_id,
        title: `${r.req_id} · ${r.title}`,
        meta: r.shall_statement || `${r.subsystem} · Rev ${r.revision}`,
        status: `${r.compliance_status || "C"} · ${r.verification_status || "open"}`,
        tone: (r.compliance_status === "NC" ? "warn" : "ok") as "ok" | "warn",
      }));
      const treeItems = productTree.map((n) => ({
        id: n.node_id,
        title: `${n.node_level} · ${n.node_id} · ${n.name}`,
        meta: `Owner: ${n.owner_role} · ${n.links?.length || 0} linked doc(s)`,
        status: n.node_level,
        tone: "neutral" as const,
      }));
      const icdItems = waypointInterfaces.map((ic) => ({
        id: ic.icd_id,
        title: `${ic.icd_id} · ${ic.from_node_id} → ${ic.to_node_id}`,
        meta: `${ic.interface_type} · Maturity: ${ic.maturity_rating} · Criticality: ${ic.criticality_rating}`,
        status: ic.status,
        tone: (ic.status === "baselined" ? "ok" : "warn") as "ok" | "warn",
      }));
      let items = [...crItems, ...reqItems, ...treeItems, ...icdItems];
      if (filterId === "crs") items = crItems;
      else if (filterId === "requirements") items = reqItems;
      else if (filterId === "tree") items = treeItems;
      else if (filterId === "interfaces") items = icdItems;
      return {
        summary: `${waypointReqs.length} reqs · ${crs.length} CRNs · ${productTree.length} nodes`,
        items,
      };
    }

    if (toolId === "gitlab") {
      const mrItems = mrs.map((m) => ({
        id: m.id,
        title: `MR ${m.id} · ${m.title}`,
        meta: `Author: ${m.author} · ${m.branch}`,
        status: m.status,
        tone: (m.status === "Merged" ? "ok" : "warn") as "ok" | "warn",
      }));
      const issueItems = issues.map((iss) => ({
        id: iss.id,
        title: `${iss.id} · ${iss.title}`,
        meta: iss.created,
        status: "Open",
        tone: "warn" as const,
      }));
      const repoItems = Object.keys(repoData?.files || {}).map((fp) => ({
        id: `file-${fp}`,
        title: fp,
        meta: "Protected main · CODEOWNERS tracked",
        status: "Tracked",
        tone: "ok" as const,
      }));
      let items = [...mrItems, ...issueItems, ...repoItems];
      if (filterId === "mrs") items = mrItems;
      else if (filterId === "issues") items = issueItems;
      else if (filterId === "repos") items = repoItems;
      return {
        summary: `${mrs.length} MR(s) · ${issues.length} issue(s) · ${Object.keys(repoData?.files || {}).length} file(s)`,
        items,
      };
    }

    return { summary: "", items: [] };
  }

  function roleToolOverview(toolId: string): string {
    const hasRestricted = actor.groups?.includes("restricted");
    if (toolId === "m365") {
      return hasRestricted
        ? `SharePoint access for ${actor.role}: inspect released general & restricted specs, revisions, and sign-offs.`
        : `Scoped SharePoint access for ${actor.role}: inspect released specs and revisions in ${actor.team_space_label}.`;
    }
    if (toolId === "teams") {
      return `Teams workspace for ${actor.role}: read live channel messages, AI replies, meetings & Adaptive Cards.`;
    }
    if (toolId === "waypoint") {
      const wpRole = waypointAllocations?.waypoint_role || "viewer";
      return `WayPoint (${wpRole}): browse Product Tree L-1–L6, read-only requirements, ICDs & Deviation/Waiver CRNs.`;
    }
    if (toolId === "gitlab") {
      return `GitLab connector for ${actor.role}: inspect Merge Requests, CI checks, CODEOWNERS & synced CR issues.`;
    }
    return "";
  }

  /* ======================== ALL TOOLS BRIEF HUB ======================== */
  if (viewMode === "hub") {
    return (
      <div className="apps-hub-shell">
        <div className="between apps-hub-header">
          <div className="row" style={{ gap: 8 }}>
            <h2 style={{ margin: 0, fontSize: 16, fontWeight: 700, letterSpacing: "-0.02em" }}>
              Connected Tools
            </h2>
            <span className="badge">{actor.email || actor.role}</span>
          </div>
          <span className="badge ok">
            {connectedCount} / {coreTools.length} connected
          </span>
        </div>

        <div className="apps-grid">
          {coreTools.map((t) => {
            const activeF = cardFilters[t.tool_id] || "all";
            const filters = toolFilters(t.tool_id);
            const brief = toolBriefRows(t.tool_id, activeF);
            const roleDesc = roleToolOverview(t.tool_id);
            return (
              <div key={t.tool_id} className="app-hub-card">
                <div className="between" style={{ alignItems: "flex-start", gap: 8, flexShrink: 0 }}>
                  <div className="row" style={{ gap: 9, alignItems: "center", minWidth: 0 }}>
                    <ToolAppIcon id={t.tool_id} size={22} />
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontWeight: 700, fontSize: 14, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {t.name}
                      </div>
                      <div className="muted" style={{ fontSize: 11 }}>{brief.summary}</div>
                    </div>
                  </div>
                  <span className="badge ok" style={{ flexShrink: 0 }}>
                    SSO Linked
                  </span>
                </div>

                <div className="app-hub-desc">{roleDesc}</div>

                <div className="row" style={{ gap: 4, flexWrap: "wrap", flexShrink: 0 }}>
                  {filters.map((f) => (
                    <button
                      key={f.id}
                      type="button"
                      className={`filter-pill ${activeF === f.id ? "active" : ""}`}
                      onClick={() => setCardFilters((prev) => ({ ...prev, [t.tool_id]: f.id }))}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>

                <div className="tool-card-scroll">
                  {brief.items.length === 0 ? (
                    <div
                      className="muted"
                      style={{
                        padding: "10px",
                        borderRadius: 8,
                        border: "1px dashed var(--line)",
                        fontSize: 12,
                        textAlign: "center",
                      }}
                    >
                      No items in this filter right now.
                    </div>
                  ) : (
                    brief.items.map((it) => (
                      <div
                        key={it.id}
                        style={{
                          padding: "7px 9px",
                          borderRadius: 8,
                          border: "1px solid var(--line)",
                          background: "var(--bg-subtle)",
                          minWidth: 0,
                        }}
                      >
                        <div className="between" style={{ gap: 8 }}>
                          <span
                            style={{
                              fontSize: 12.5,
                              fontWeight: 600,
                              overflow: "hidden",
                              textOverflow: "ellipsis",
                              whiteSpace: "nowrap",
                            }}
                          >
                            {it.title}
                          </span>
                          <span className={`badge ${it.tone === "neutral" ? "" : it.tone}`} style={{ fontSize: 10, flexShrink: 0 }}>
                            {it.status}
                          </span>
                        </div>
                        <div className="muted" style={{ fontSize: 11, marginTop: 2, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {it.meta}
                        </div>
                      </div>
                    ))
                  )}
                </div>

                <div className="row" style={{ gap: 6, marginTop: "auto", paddingTop: 2, flexShrink: 0 }}>
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ flex: 1, height: 30, fontSize: 12.5 }}
                    onClick={() => {
                      onSelectTool(t.tool_id);
                      onViewModeChange?.("app");
                    }}
                  >
                    Open {TOOL_SPACE_NAMES[t.tool_id]?.replace("Microsoft ", "") || "Space"}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  /* ======================== FULL-WIDTH SINGLE TOOL SPACE ======================== */
  const toolId = activeTool?.tool_id || "m365";
  const accountEmail = activeTool?.account_email || actor.email || actor.user_id;
  const entraRole = activeTool?.entra_role || actor.entra_role || actor.role;

  const m365History = historyFor("m365");
  const teamsHistory = historyFor("teams");
  const wpHistory = historyFor("waypoint");
  const gitlabHistory = historyFor("gitlab");

  const combinedM365Rows = [
    ...docs.map((d) => ({
      key: `doc-${d.id}`,
      docId: d.doc_id,
      title: d.title,
      revision: d.revision,
      kind: d.status === "Approved" || d.status === "Rejected" ? "Approval Decision" : "Pending Sign-Off",
      status: d.status,
      tone: (d.status === "Approved" ? "ok" : d.status === "Rejected" ? "bad" : "warn") as "ok" | "warn" | "bad",
      owner: `Submitted by ${d.submitted_by} · ${approversLabel(d.stages)}`,
      date: d.submitted,
      href: undefined as string | undefined,
      mine: isBySignedInUser(actor, d.submitted_by, approversLabel(d.stages)),
      bucket: "approvals" as const,
    })),
    ...registerRows.map((r) => ({
      key: `reg-${r.doc_id}-${r.revision}`,
      docId: r.doc_id,
      title: r.title,
      revision: r.revision,
      kind: r.access_group === "restricted" ? "Restricted Spec" : "SharePoint Library",
      status: r.status,
      tone: "ok" as const,
      owner:
        r.updated_by && r.updated_by !== r.released_by
          ? `${r.released_by || "Engineering Lead"} (Updated by ${r.updated_by})`
          : r.released_by || "Engineering Lead",
      date: r.release_date,
      href: fileHref(r.file, actor.user_id),
      mine: isBySignedInUser(actor, r.released_by, r.updated_by, r.released_by_email, r.released_by_handle),
      bucket: "released" as const,
    })),
  ];
  const visibleM365Rows =
    m365Tab === "released"
      ? combinedM365Rows.filter((r) => r.bucket === "released")
      : m365Tab === "approvals"
      ? combinedM365Rows.filter((r) => r.bucket === "approvals")
      : combinedM365Rows;

  const repoEntries = Object.entries(repoData?.files || {});
  const codeowners = repoData?.codeowners || [];

  return (
    <div className="tool-space-shell">
      {/* Single Full-Width Tool Space Topbar */}
      <div className="tool-space-topbar">
        <div className="row" style={{ gap: 12, flexWrap: "wrap", minWidth: 0 }}>
          <button
            type="button"
            className="btn"
            style={{ fontSize: 12 }}
            onClick={() => onViewModeChange?.("hub")}
          >
            ← All Tools
          </button>
          {activeTool && (
            <div className="row" style={{ gap: 9, minWidth: 0 }}>
              <ToolAppIcon id={activeTool.tool_id} size={22} />
              <div style={{ minWidth: 0 }}>
                <div style={{ fontWeight: 700, fontSize: 16 }}>
                  {TOOL_SPACE_NAMES[activeTool.tool_id] || activeTool.name}
                </div>
                <div className="muted" style={{ fontSize: 12 }}>
                  Connected as <b>{actor.name || actor.role}</b> ({accountEmail}) · Entra Role: <b>{entraRole}</b>
                  {activeTool.scopes?.length ? ` · Scopes: ${activeTool.scopes.join(", ")}` : ""}
                </div>
              </div>
            </div>
          )}
        </div>
        <span className="badge ok">SSO Linked</span>
      </div>

      {/* ================== MICROSOFT 365 SPACE (UNIFIED FULL-WIDTH) ================== */}
      {toolId === "m365" && (
        <>
          <div className="tool-space-filters">
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              {(
                [
                  { id: "all", label: `All Documents (${combinedM365Rows.length})` },
                  { id: "released", label: `SharePoint Library (${registerRows.length})` },
                  { id: "approvals", label: `Approvals (${docs.length})` },
                  { id: "history", label: `Your Activity (${m365History.length})` },
                ] as const
              ).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`filter-pill ${m365Tab === t.id ? "active" : ""}`}
                  style={{ padding: "5px 12px", fontSize: 12 }}
                  onClick={() => setM365Tab(t.id)}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <span className="muted" style={{ fontSize: 12 }}>
              Site: <span className="mono">/sites/KestrelKR1</span>
            </span>
          </div>

          {m365Tab === "history" ? (
            <ToolHistoryTable
              items={m365History}
              emptyText={`No recorded SharePoint / Word actions yet for ${accountEmail}.`}
            />
          ) : (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Document</th>
                    <th>Title</th>
                    <th>Scope</th>
                    <th>Rev</th>
                    <th>Status</th>
                    <th>Owner / Approved By</th>
                    <th>Date</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleM365Rows.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="muted" style={{ textAlign: "center", padding: 18 }}>
                        No SharePoint items in this view for {actor.role}.
                      </td>
                    </tr>
                  ) : (
                    visibleM365Rows.map((r) => (
                      <tr key={r.key}>
                        <td style={{ whiteSpace: "nowrap" }}>
                          {r.href ? (
                            <a href={r.href} target="_blank" rel="noreferrer" className="mono" style={{ color: "var(--accent)", fontWeight: 700 }}>
                              {r.docId}
                            </a>
                          ) : (
                            <span className="mono"><b>{r.docId}</b></span>
                          )}
                        </td>
                        <td>
                          <b>{r.title}</b>
                          {r.mine && <span className="badge ok" style={{ fontSize: 10, marginLeft: 6 }}>Yours</span>}
                        </td>
                        <td><span className="badge">{r.kind}</span></td>
                        <td className="mono">{r.revision}</td>
                        <td><span className={`badge ${r.tone}`}>{r.status}</span></td>
                        <td style={{ fontSize: 12 }}>{r.owner}</td>
                        <td className="muted mono" style={{ fontSize: 11.5, whiteSpace: "nowrap" }}>{r.date}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {/* ================== MICROSOFT TEAMS SPACE (CHANNEL CHATS + CALLS + CARDS + HISTORY) ================== */}
      {toolId === "teams" && (
        <>
          <div className="tool-space-filters">
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              {(
                [
                  { id: "all", label: `All Activity (${teamsMessages.length + meetings.length + teamsCards.length})` },
                  { id: "chats", label: `Channel Chats (${teamsMessages.length})` },
                  { id: "meetings", label: `Meetings & Calls (${meetings.length})` },
                  { id: "cards", label: `Adaptive Cards (${teamsCards.length})` },
                  { id: "history", label: `Your Activity (${teamsHistory.length})` },
                ] as const
              ).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`filter-pill ${teamsTab === t.id ? "active" : ""}`}
                  style={{ padding: "5px 12px", fontSize: 12 }}
                  onClick={() => setTeamsTab(t.id)}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <span className="muted" style={{ fontSize: 12 }}>
              Team Space: <b>{actor.team_space_label}</b>
            </span>
          </div>

          {teamsTab === "history" && (
            <ToolHistoryTable
              items={teamsHistory}
              emptyText={`No recorded Teams actions yet for ${accountEmail}.`}
            />
          )}

          {(teamsTab === "all" || teamsTab === "chats") && (
            <div className="teams-feed">
              {teamsMessages.length === 0 ? (
                <div className="muted" style={{ fontSize: 12.5 }}>No channel messages in your Team Space scope.</div>
              ) : (
                teamsMessages.map((m) => {
                  const mine = isBySignedInUser(actor, m.sender_id, m.sender_email, m.sender_handle);
                  return (
                    <div key={m.msg_id} className="teams-msg-row">
                      <div className="between" style={{ gap: 8, flexWrap: "wrap" }}>
                        <div className="row" style={{ gap: 7, flexWrap: "wrap" }}>
                          <span className="badge">{m.channel}</span>
                          <span style={{ fontWeight: 700, fontSize: 13 }}>{m.sender_name}</span>
                          <span className="mono muted" style={{ fontSize: 11.5 }}>{m.sender_handle} ({m.sender_email})</span>
                          {mine && <span className="badge ok" style={{ fontSize: 10 }}>You</span>}
                        </div>
                        <span className="muted mono" style={{ fontSize: 11 }}>{m.timestamp}</span>
                      </div>
                      <div style={{ fontSize: 13, lineHeight: 1.5 }}>{m.text}</div>
                      {m.reply_by_ai && (
                        <div className="teams-ai-reply">
                          <b>Cosmo Assistant in Teams:</b> {m.reply_by_ai}
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}

          {(teamsTab === "all" || teamsTab === "meetings") && meetings.length > 0 && (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Meeting / Call</th>
                    <th>Organizer</th>
                    <th>Auto-Prepared Brief</th>
                    <th>Channel</th>
                  </tr>
                </thead>
                <tbody>
                  {meetings.map((m) => (
                    <tr key={m.meeting_id}>
                      <td className="mono" style={{ whiteSpace: "nowrap" }}><b>{m.time}</b></td>
                      <td><b>{m.title}</b></td>
                      <td style={{ whiteSpace: "nowrap" }}>{m.organizer}</td>
                      <td style={{ fontSize: 12 }}>{m.prep_note}</td>
                      <td><span className="badge ok">{m.platform}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {(teamsTab === "all" || teamsTab === "cards") && teamsCards.length > 0 && (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Adaptive Card</th>
                    <th>Summary</th>
                    <th>Target</th>
                    <th>Status</th>
                    <th>Created</th>
                  </tr>
                </thead>
                <tbody>
                  {teamsCards.map((c) => {
                    const mine = isBySignedInUser(actor, c.target_role, c.title);
                    return (
                      <tr key={c.card_id}>
                        <td>
                          <b>{c.title}</b>
                          {mine && <span className="badge ok" style={{ fontSize: 10, marginLeft: 6 }}>Assigned</span>}
                        </td>
                        <td style={{ fontSize: 12 }}>{c.summary}</td>
                        <td className="mono">{c.target_role}</td>
                        <td><span className="badge">{c.status}</span></td>
                        <td className="muted mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{c.created_at}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {/* ================== WAYPOINT SPACE (UNIFIED FULL-WIDTH) ================== */}
      {toolId === "waypoint" && (
        <>
          <div className="tool-space-filters">
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              {(
                [
                  { id: "requirements", label: `Requirements (${waypointReqs.length})` },
                  { id: "crns", label: `CRNs & Allocations (${crs.length})` },
                  { id: "tree", label: `Product Tree L-1–L6 (${productTree.length})` },
                  { id: "interfaces", label: `Interfaces / ICDs (${waypointInterfaces.length})` },
                  { id: "history", label: `Your History (${wpHistory.length})` },
                ] as const
              ).map((tabItem) => (
                <button
                  key={tabItem.id}
                  type="button"
                  className={`filter-pill ${wpTab === tabItem.id ? "active" : ""}`}
                  style={{ padding: "5px 12px", fontSize: 12 }}
                  onClick={() => setWpTab(tabItem.id)}
                >
                  {tabItem.label}
                </button>
              ))}
            </div>
            <span className="muted" style={{ fontSize: 12 }}>
              Project: <b>{waypointProjects.map((p) => p.name).join(" / ") || "Kestrel KR-1"}</b> · Role: <b>{waypointAllocations?.waypoint_role || "viewer"}</b> · Owned nodes: <b>{waypointAllocations?.owned_nodes.length || 0}</b>
            </span>
          </div>

          {wpTab === "requirements" && (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Req ID</th>
                    <th>Product Node</th>
                    <th>Shall Statement</th>
                    <th>Type</th>
                    <th>Verification</th>
                    <th>Compliance</th>
                  </tr>
                </thead>
                <tbody>
                  {waypointReqs.map((r) => (
                    <tr key={r.req_id}>
                      <td className="mono" style={{ whiteSpace: "nowrap" }}><b>{r.req_id}</b></td>
                      <td className="mono" style={{ whiteSpace: "nowrap" }}>{r.product_id || r.subsystem}</td>
                      <td style={{ fontSize: 12, minWidth: 260 }}>{r.shall_statement || r.title}</td>
                      <td><span className="badge">{r.req_type || "mechanical"}</span></td>
                      <td style={{ fontSize: 11.5, whiteSpace: "nowrap" }}>
                        {(r.verification_methods || []).join(", ")} ({r.verification_status || "open"})
                      </td>
                      <td>
                        <span className={`badge ${r.compliance_status === "NC" ? "warn" : "ok"}`}>
                          {r.compliance_status || "C"}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {wpTab === "crns" && (
            <>
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>CRN</th>
                      <th>Type</th>
                      <th>Requirement</th>
                      <th>Reason / Delta</th>
                      <th>Artifact</th>
                      <th>Raised By</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {crs.map((cr) => {
                      const mine = isBySignedInUser(actor, cr.staged_by);
                      return (
                        <tr key={cr.cr_id}>
                          <td className="mono"><b>{cr.crn_label || cr.cr_id}</b></td>
                          <td><span className="badge">{(cr.change_type || "deviation").toUpperCase()}</span></td>
                          <td className="mono"><b>{cr.req_id}</b></td>
                          <td style={{ fontSize: 12 }}>{cr.reason || cr.diff.delta_summary}</td>
                          <td className="mono" style={{ fontSize: 11.5 }}>{cr.artifact}</td>
                          <td style={{ fontSize: 12 }}>
                            {cr.staged_by}
                            {mine && <span className="badge ok" style={{ fontSize: 10, marginLeft: 6 }}>You</span>}
                          </td>
                          <td>
                            <span className={`badge ${cr.status === "Committed" || cr.status === "Submitted" ? "ok" : "warn"}`}>
                              {cr.status}
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {waypointAllocations && waypointAllocations.owned_nodes.length > 0 && (
                <div className="table-scroll">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Level</th>
                        <th>Allocated Node</th>
                        <th>Component Name</th>
                        <th>Assignment</th>
                      </tr>
                    </thead>
                    <tbody>
                      {waypointAllocations.owned_nodes.map((n) => (
                        <tr key={n.node_id}>
                          <td className="mono"><b>{n.node_level}</b></td>
                          <td className="mono"><b>{n.node_id}</b></td>
                          <td>{n.name}</td>
                          <td><span className="badge ok">Owned by {accountEmail}</span></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}

          {wpTab === "tree" && (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Level</th>
                    <th>Node ID</th>
                    <th>Name</th>
                    <th>Parent</th>
                    <th>Owner</th>
                    <th>Linked Documents</th>
                  </tr>
                </thead>
                <tbody>
                  {productTree.map((n) => (
                    <tr key={n.node_id}>
                      <td className="mono"><b>{n.node_level}</b></td>
                      <td className="mono"><b>{n.node_id}</b></td>
                      <td><b>{n.name}</b></td>
                      <td className="mono">{n.parent_id || "Root"}</td>
                      <td style={{ fontSize: 12 }}>{n.owner_role}</td>
                      <td style={{ fontSize: 11.5 }}>
                        {n.links && n.links.length > 0
                          ? n.links.map((lk) => `${lk.section}: ${lk.label}`).join(" · ")
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {wpTab === "interfaces" && (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>ICD ID</th>
                    <th>From → To</th>
                    <th>Type</th>
                    <th>Maturity</th>
                    <th>Criticality</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {waypointInterfaces.map((ic) => (
                    <tr key={ic.icd_id}>
                      <td className="mono" style={{ whiteSpace: "nowrap" }}><b>{ic.icd_id}</b></td>
                      <td className="mono" style={{ whiteSpace: "nowrap" }}>{ic.from_node_id} → {ic.to_node_id}</td>
                      <td>{ic.interface_type}</td>
                      <td>{ic.maturity_rating}</td>
                      <td>{ic.criticality_rating}</td>
                      <td>
                        <span className={`badge ${ic.status === "baselined" ? "ok" : "warn"}`}>
                          {ic.status}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {wpTab === "history" && (
            <ToolHistoryTable
              items={wpHistory}
              emptyText={`No recorded WayPoint CRN or requirement checks yet for ${accountEmail}.`}
            />
          )}
        </>
      )}

      {/* ================== GITLAB SPACE (UNIFIED FULL-WIDTH) ================== */}
      {toolId === "gitlab" && (
        <>
          <div className="tool-space-filters">
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              {(
                [
                  { id: "work", label: `Merge Requests & Issues (${mrs.length + issues.length})` },
                  { id: "repos", label: `Repositories & CODEOWNERS (${repoEntries.length})` },
                  { id: "history", label: `Your Activity (${gitlabHistory.length})` },
                ] as const
              ).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`filter-pill ${glTab === t.id ? "active" : ""}`}
                  style={{ padding: "5px 12px", fontSize: 12 }}
                  onClick={() => setGlTab(t.id)}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <span className="muted" style={{ fontSize: 12 }}>
              Branch policy: <span className="mono">main</span> protected · CODEOWNERS enforced
            </span>
          </div>

          {glTab === "work" && (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Kind</th>
                    <th>Title &amp; Scope</th>
                    <th>Branch / Ref</th>
                    <th>CI &amp; Approvals</th>
                    <th>Date</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {mrs.map((m) => {
                    const mine = isBySignedInUser(actor, m.author, ...Object.values(m.approvals));
                    const checksOk = (m.checks || []).every((c) => c.ok);
                    const approvers = Object.entries(m.approvals || {})
                      .map(([k, v]) => `${k}: ${v ? "Approved" : "Pending"}`)
                      .join(", ");
                    return (
                      <tr key={m.id}>
                        <td className="mono"><b>{m.id}</b></td>
                        <td><span className="badge">MR</span></td>
                        <td>
                          <b>{m.title}</b>
                          {mine && <span className="badge ok" style={{ fontSize: 10, marginLeft: 6 }}>Yours</span>}
                          <div className="muted" style={{ fontSize: 11.5 }}>{m.description}</div>
                        </td>
                        <td className="mono" style={{ fontSize: 11.5 }}>{m.branch}</td>
                        <td style={{ fontSize: 11.5 }}>
                          <span className={`badge ${checksOk ? "ok" : "bad"}`} style={{ marginRight: 6 }}>
                            {checksOk ? "CI Passed" : "CI Failed"}
                          </span>
                          <span>{approvers || m.author}</span>
                        </td>
                        <td className="muted mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{m.created}</td>
                        <td>
                          <span className={`badge ${m.status === "Merged" ? "ok" : "warn"}`}>{m.status}</span>
                        </td>
                      </tr>
                    );
                  })}
                  {issues.map((iss) => (
                    <tr key={iss.id}>
                      <td className="mono"><b>{iss.id}</b></td>
                      <td><span className="badge warn">Issue</span></td>
                      <td>
                        <b>{iss.title}</b>
                        <div className="muted" style={{ fontSize: 11.5 }}>{iss.body}</div>
                      </td>
                      <td className="mono" style={{ fontSize: 11.5 }}>WayPoint Sync</td>
                      <td style={{ fontSize: 11.5 }}>Tracked in CR-302</td>
                      <td className="muted mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{iss.created}</td>
                      <td><span className="badge warn">Open</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {glTab === "repos" && (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>File Path</th>
                    <th>CODEOWNER</th>
                    <th>Live Tracked Content</th>
                  </tr>
                </thead>
                <tbody>
                  {repoEntries.map(([fpath, content]) => {
                    const matched = codeowners.find(([pat]) =>
                      pat.endsWith("*") ? fpath.startsWith(pat.slice(0, -1)) : fpath === pat
                    );
                    const ownerRole = matched?.[1] || "role_systems_ai";
                    const mine = isBySignedInUser(actor, ownerRole);
                    return (
                      <tr key={fpath}>
                        <td className="mono" style={{ whiteSpace: "nowrap" }}><b>{fpath}</b></td>
                        <td style={{ whiteSpace: "nowrap" }}>
                          <span className="mono">{ownerRole}</span>
                          {mine && <span className="badge ok" style={{ fontSize: 10, marginLeft: 6 }}>Your scope</span>}
                        </td>
                        <td className="mono" style={{ fontSize: 11.5, whiteSpace: "pre-wrap" }}>{content}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {glTab === "history" && (
            <ToolHistoryTable
              items={gitlabHistory}
              emptyText={`No recorded GitLab MR or repository actions yet for ${accountEmail}.`}
            />
          )}
        </>
      )}
    </div>
  );
}
