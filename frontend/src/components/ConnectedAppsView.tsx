"use client";
import { AppActivity } from "./AppActivity";
import { useEffect, useState } from "react";
import { apiGet, fileHref } from "@/lib/api";
import { githubEmptyText, pullBadge, runBadge, runPrChecks } from "@/lib/github";
import type {
  ApprovalDoc,
  CalendarMeeting,
  GitHubData,
  GitHubPrCheckResult,
  ProductTreeNode,
  RegisterRow,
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
import { MicrosoftLivePanel } from "./MicrosoftLivePanel";
import { WaypointSignIn } from "./WaypointSignIn";
import { stateBadge } from "./LiveToolsPanel";
import type { LiveToolsStatus } from "@/lib/types";
import { useGitHubWorkbench } from "./GitHubWorkbench";

const TOOL_SPACE_NAMES: Record<string, string> = {
  m365: "Documents · SharePoint & OneDrive",
  teams: "Conversations · Microsoft Teams",
  waypoint: "Engineering record · WayPoint",
  github: "Code · GitHub",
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
  github,
  toolHistory = [],
  onRefresh,
  onAskToolInChat,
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
  github: GitHubData;
  toolHistory?: ToolHistoryItem[];
  onRefresh?: () => void;
}) {
  const [m365Tab, setM365Tab] = useState<"approvals" | "history">("history");
  const [teamsTab, setTeamsTab] = useState<"cards" | "history">("history");
  const [wpTab, setWpTab] = useState<"requirements" | "crns" | "tree" | "interfaces" | "history">("requirements");
  const [ghTab, setGhTab] = useState<"pulls" | "issues" | "actions" | "activity" | "codeowners" | "history">("pulls");
  const [prChecks, setPrChecks] = useState<Record<number, GitHubPrCheckResult | { error: string } | "running">>({});
  // GitHub workbench (you act inside the tool; Cosmo diagnoses and drafts; every write is preview -> confirm).
  const workbench = useGitHubWorkbench(
    actor.user_id,
    (prompt) => onAskToolInChat?.("github", prompt),
    () => onRefresh?.(),
  );

  // Live Microsoft 365 overview for the signed-in account (delegated Graph); drives the hub cards.
  type MsSection<T> = { items: T[]; skipped: string | null; error: string | null };
  const [msLive, setMsLive] = useState<{
    connected: boolean;
    recent_files?: MsSection<{ id: string; name: string; modified?: string; is_folder?: boolean; web_url?: string }>;
    sites?: MsSection<{ id: string; name: string; web_url?: string }>;
    teams?: MsSection<{ id: string; name: string; description?: string }>;
    events?: MsSection<{ subject: string; start?: string; online?: boolean; web_url?: string }>;
  } | null>(null);
  const [gitlabAct, setGitlabAct] = useState<{ items: { kind: string; title: string; when?: string; url?: string; where?: string }[];
    skipped?: string[]; connected?: boolean; project?: string } | null>(null);
  useEffect(() => {
    apiGet<typeof gitlabAct>("/api/gitlab/activity", actor.user_id)
      .then(setGitlabAct)
      .catch(() => setGitlabAct({ items: [], skipped: ["GitLab did not answer just now."] }));
  }, [actor.user_id]);
  useEffect(() => {
    apiGet<typeof msLive>("/api/m365/overview", actor.user_id)
      .then(setMsLive)
      .catch(() => setMsLive({ connected: false }));
  }, [actor.user_id]);
  const msFmt = (d?: string) => (d ? d.slice(0, 16).replace("T", " ") : "");

  const [cardFilters, setCardFilters] = useState<Record<string, string>>({
    m365: "all",
    teams: "all",
    waypoint: "all",
    github: "all",
    gitlab: "all",
  });

  const coreTools = tools.filter((t) => t.builtin !== false);
  const [live, setLive] = useState<LiveToolsStatus | null>(null);
  const [, setLiveErr] = useState("");
  const loadLive = () =>
    apiGet<LiveToolsStatus>("/api/aios/tools/live", actor.user_id)
      .then((d) => { setLive(d); setLiveErr(""); })
      .catch((e: unknown) => setLiveErr(e instanceof Error ? e.message : String(e)));
  useEffect(() => {
    loadLive();
    const id = window.setInterval(loadLive, 15000);
    return () => window.clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actor.user_id]);
  const liveState = (toolId: string): string | undefined => {
    if (toolId === "gitlab") return gitlabAct ? (gitlabAct.connected ? "ready" : "not_configured") : undefined;
    const key = toolId === "github" ? "github" : toolId === "waypoint" ? "waypoint" : ["m365", "teams"].includes(toolId) ? "microsoft" : "";
    return key ? live?.connectors[key]?.state : undefined;
  };
  const activeTool = coreTools.find((t) => t.tool_id === selectedTool) || coreTools[0];

  const historyFor = (toolId: string) =>
    toolHistory.filter((h) => h.tool_id === toolId || h.tool_id === "all");

  function toolFilters(toolId: string): { id: string; label: string }[] {
    const hasRestricted = actor.groups?.includes("restricted");
    if (toolId === "m365") {
      void hasRestricted;
      return [
        { id: "all", label: "All" },
        { id: "recent", label: "Recent files" },
        { id: "sites", label: "Sites" },
        { id: "approvals", label: "Review queue" },
      ];
    }
    if (toolId === "teams") {
      return [
        { id: "all", label: "All" },
        { id: "teams", label: "Teams" },
        { id: "meetings", label: "Meetings" },
        { id: "cards", label: "In-app cards" },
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
        { id: "Merge request", label: "Merge requests" },
        { id: "Issue", label: "Issues" },
        { id: "Pipeline", label: "Pipelines" },
      ];
    }
    if (toolId === "github") {
      return [
        { id: "all", label: "All" },
        { id: "pulls", label: "Pull Requests" },
        { id: "issues", label: "Issues" },
        { id: "runs", label: "Actions" },
      ];
    }
    return [{ id: "all", label: "All" }];
  }

  function toolBriefRows(
    toolId: string,
    filterId: string
  ): {
    summary: string;
    items: { id: string; title: string; meta: string; status: string; tone: "ok" | "warn" | "bad" | "neutral"; url?: string }[];
  } {
    if (toolId === "m365") {
      const pendingList = docs.filter((d) => d.status !== "Approved" && d.status !== "Rejected");
      const approvalItems = docs.map((d) => ({
        id: `app-${d.id}`,
        title: `${d.doc_id} Rev ${d.revision} · ${d.title}`,
        meta: `Review queue · ${d.submitted}`,
        status: d.status,
        tone: (d.status === "Approved" ? "ok" : d.status === "Rejected" ? "bad" : "warn") as "ok" | "warn" | "bad",
      }));
      const recentItems = (msLive?.recent_files?.items || []).map((f) => ({
        id: `f-${f.id}`,
        title: f.name,
        meta: f.modified ? `Modified ${msFmt(f.modified)}` : "Recent in OneDrive / SharePoint",
        status: f.is_folder ? "Folder" : "File",
        tone: "neutral" as const,
        url: f.web_url,
      }));
      const siteItems = (msLive?.sites?.items || []).map((x) => ({
        id: `s-${x.id}`,
        title: x.name,
        meta: x.web_url ? x.web_url.replace(/^https?:\/\//, "") : "SharePoint site",
        status: "Site",
        tone: "ok" as const,
        url: x.web_url,
      }));
      let items = [...recentItems, ...siteItems, ...approvalItems];
      if (filterId === "recent") items = recentItems;
      else if (filterId === "sites") items = siteItems;
      else if (filterId === "approvals") items = approvalItems;
      const summary = !msLive
        ? "Loading live Microsoft 365..."
        : !msLive.connected
        ? "Microsoft session ended · sign in again"
        : `${siteItems.length} site(s) · ${recentItems.length} recent file(s) · ${pendingList.length} pending review`;
      return { summary, items };
    }

    if (toolId === "teams") {
      const teamItems = (msLive?.teams?.items || []).map((t) => ({
        id: `t-${t.id}`,
        title: t.name,
        meta: t.description || "Microsoft Teams team",
        status: "Team",
        tone: "ok" as const,
      }));
      const meetingItems = (msLive?.events?.items || []).map((e, i) => ({
        id: `e-${i}-${e.start}`,
        title: e.subject,
        meta: `${msFmt(e.start)}${e.online ? " · Teams meeting" : ""}`,
        status: "Meeting",
        tone: "neutral" as const,
        url: e.web_url,
      }));
      const cItems = teamsCards.map((c) => ({
        id: c.card_id,
        title: c.title.replace(/^Automation:\s*/i, ""),
        meta: `In-app card · ${c.created_at}`,
        status: c.status,
        tone: "neutral" as const,
      }));
      let items = [...teamItems, ...meetingItems, ...cItems];
      if (filterId === "teams") items = teamItems;
      else if (filterId === "meetings") items = meetingItems;
      else if (filterId === "cards") items = cItems;
      const teamsNote = msLive?.teams?.skipped ? " · teams skipped" : "";
      const summary = !msLive
        ? "Loading live Microsoft Teams..."
        : !msLive.connected
        ? "Microsoft session ended · sign in again"
        : `${teamItems.length} team(s)${teamsNote} · ${meetingItems.length} meeting(s) · ${cItems.length} in-app card(s)`;
      return { summary, items };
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

    if (toolId === "github") {
      const pullItems = github.pulls.items.map((p) => ({
        id: `pr-${p.number}`,
        title: `PR #${p.number} · ${p.title}`,
        meta: `${p.author ?? "unknown"} · ${p.head_ref} → ${p.base_ref}`,
        status: pullBadge(p).label,
        tone: (pullBadge(p).cls === "ok" ? "ok" : "warn") as "ok" | "warn",
      }));
      const issueItems = github.issues.items.map((iss) => ({
        id: `is-${iss.number}`,
        title: `#${iss.number} · ${iss.title}`,
        meta: `${iss.author ?? "unknown"} · ${iss.updated_at ?? ""}`,
        status: iss.state,
        tone: "neutral" as const,
      }));
      const runItems = github.runs.items.map((r) => ({
        id: `run-${r.id}`,
        title: `${r.name} #${r.run_number}`,
        meta: `${r.event} · ${r.branch} · ${r.actor ?? ""}`,
        status: runBadge(r).label,
        tone: (runBadge(r).cls === "ok" ? "ok" : runBadge(r).cls === "bad" ? "bad" : "warn") as "ok" | "warn" | "bad",
      }));
      let items = [...pullItems, ...issueItems, ...runItems];
      if (filterId === "pulls") items = pullItems;
      else if (filterId === "issues") items = issueItems;
      else if (filterId === "runs") items = runItems;
      return {
        summary: github.pulls.configured
          ? `${github.pulls.repo} · ${pullItems.length} open PR(s) · ${issueItems.length} issue(s) · ${runItems.length} run(s)`
          : githubEmptyText(github.pulls, "pull requests"),
        items,
      };
    }

    if (toolId === "gitlab") {
      const all = (gitlabAct?.items || []).map((x, i) => ({
        id: `gl-${i}`, title: x.title, meta: `${x.where ? `${x.where} · ` : ""}${msFmt(x.when)}`, status: x.kind,
        tone: "neutral" as const, url: x.url,
      }));
      const items = filterId === "all" ? all : all.filter((x) => x.status === filterId);
      const summary = !gitlabAct ? "Loading GitLab..." : !gitlabAct.connected ? "Not connected yet"
        : `${gitlabAct.project || "GitLab project"} · ${all.filter((x) => x.status === "Merge request").length} merge request(s) · ${all.filter((x) => x.status === "Issue").length} issue(s)`;
      return { summary, items };
    }

    return { summary: "", items: [] };
  }

  function roleToolOverview(toolId: string): string {
    const hasRestricted = actor.groups?.includes("restricted");
    if (toolId === "m365") {
      void hasRestricted;
      return "Documents app · reads SharePoint and OneDrive live, as you. Answers cite the exact file and page.";
    }
    if (toolId === "teams") {
      return "Conversations app · chats, channels and meetings, read live as you. Nothing is posted without your approval.";
    }
    if (toolId === "waypoint") {
      const wpRole = waypointAllocations?.waypoint_role || "viewer";
      return `Engineering record · product tree, requirements, ICDs and change requests (${wpRole}). Changes wait for your approval.`;
    }
    if (toolId === "gitlab") {
      return gitlabAct && !gitlabAct.connected
        ? "Code app · connect GitLab to see merge requests, issues and pipelines. Merges always wait for your approval."
        : "Code app · merge requests, issues and pipelines, read with your GitLab access. Merges wait for your approval.";
    }
    if (toolId === "github") {
      return `Code app · pull requests, issues and CI runs${github.pulls.repo ? ` in ${github.pulls.repo}` : ""}. Fixes are drafted; merges wait for your approval.`;
    }
    return "";
  }

  if (viewMode === "hub") {
    return (
      <div className="apps-hub-shell">
        <div className="between apps-hub-header">
          <div className="row" style={{ gap: 8 }}>
            <div>
              <h2 style={{ margin: 0, fontSize: 16, fontWeight: 700, letterSpacing: "-0.02em" }}>Apps</h2>
              <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                The apps Cosmo works across. Reads run live with your own access; every change waits for your review.
              </div>
            </div>
          </div>
          {live && (
            <span className="badge ok">
              {coreTools.filter((t) => ["ready", "partial", "source_enforced"].includes(liveState(t.tool_id) ?? "")).length} /{" "}
              {coreTools.length} connected
            </span>
          )}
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
                  <div className="row" style={{ gap: 9, alignItems: "center", minWidth: 0, flex: 1, flexWrap: "nowrap" }}>
                    <ToolAppIcon id={t.tool_id} size={22} />
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ fontWeight: 700, fontSize: 14, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {t.name}
                      </div>
                      <div className="muted" title={brief.summary}
                           style={{ fontSize: 11, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {brief.summary}
                      </div>
                    </div>
                  </div>
                  <span style={{ flexShrink: 0 }} title="Live state from your token / the source system">
                    {stateBadge(liveState(t.tool_id) ?? (t.connected ? "source_enforced" : "blocked"))}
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
                          {it.url ? (
                            <a
                              href={it.url}
                              target="_blank"
                              rel="noreferrer"
                              title={`Open ${it.title}`}
                              style={{ fontSize: 12.5, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
                                       minWidth: 0, color: "var(--accent, #2563eb)", textDecoration: "none" }}
                            >
                              {it.title}
                            </a>
                          ) : (
                            <span
                              style={{ fontSize: 12.5, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0 }}
                            >
                              {it.title}
                            </span>
                          )}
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
                    Open {t.name}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  const toolId = activeTool?.tool_id || "m365";

  const m365History = historyFor("m365");
  const teamsHistory = historyFor("teams");
  const wpHistory = historyFor("waypoint");
  const githubHistory = historyFor("github");

  async function handleRunPrChecks(number: number) {
    setPrChecks((prev) => ({ ...prev, [number]: "running" }));
    try {
      const res = await runPrChecks(actor.user_id, number);
      setPrChecks((prev) => ({ ...prev, [number]: res }));
      onRefresh?.();
    } catch (e) {
      setPrChecks((prev) => ({ ...prev, [number]: { error: e instanceof Error ? e.message : "Check failed" } }));
    }
  }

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
  const visibleM365Rows = combinedM365Rows.filter((r) => r.bucket === "approvals");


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
            ← All apps
          </button>
          {activeTool && (
            <div className="row" style={{ gap: 9, minWidth: 0 }}>
              <ToolAppIcon id={activeTool.tool_id} size={22} />
              <div style={{ minWidth: 0 }}>
                <div style={{ fontWeight: 700, fontSize: 16 }}>
                  {TOOL_SPACE_NAMES[activeTool.tool_id] || activeTool.name}
                </div>
                <div className="muted" style={{ fontSize: 12 }}>
                  Runs with your own access · reads are live · changes wait for your review
                </div>
              </div>
            </div>
          )}
        </div>
        <span className="badge ok">Connected</span>
      </div>

      {(toolId === "m365" || toolId === "teams") && <MicrosoftLivePanel actor={actor} focus={toolId} />}
      {toolId === "waypoint" && <WaypointSignIn userId={actor.user_id} />}
      {toolId === "gitlab" && (
        <>
          <AppActivity app="gitlab" userId={actor.user_id} kinds={["Merge request", "Issue", "Pipeline"]} />
        </>
      )}

      {/* ================== MICROSOFT 365 SPACE (UNIFIED FULL-WIDTH) ================== */}
      {toolId === "m365" && (
        <>
          <div className="tool-space-filters">
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              {(
                [
                  { id: "history", label: "Activity" },
                  { id: "approvals", label: `Review queue (${docs.length})` },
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
              Your files, newest first · open any item in Microsoft 365
            </span>
          </div>

          {m365Tab === "history" ? (
            <AppActivity app="m365" userId={actor.user_id} />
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
                        Nothing is waiting for review. Documents submitted for two-step sign-off appear here.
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
                  { id: "history", label: "Activity" },
                  ...(teamsCards.length ? [{ id: "cards", label: `Cosmo cards (${teamsCards.length})` }] : []),
                ] as { id: "history" | "cards"; label: string }[]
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
              Your meetings and chats, newest first · open any item in Teams
            </span>
          </div>

          {teamsTab === "history" && <AppActivity app="teams" userId={actor.user_id} />}

          {teamsTab === "cards" && teamsCards.length === 0 && (
            <div className="muted" style={{ fontSize: 12.5, padding: 10 }}>
              No in-app cards yet. Workflow and approval cards appear here; live teams, channels and meetings are above.
            </div>
          )}
          {teamsTab === "cards" && teamsCards.length > 0 && (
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
              Project: <b>{waypointProjects.map((p) => p.name).join(" / ") || "No WayPoint project connected"}</b> · Role: <b>{waypointAllocations?.waypoint_role || "viewer"}</b> · Owned nodes: <b>{waypointAllocations?.owned_nodes.length || 0}</b>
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
                          <td><span className="badge ok">Yours</span></td>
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
              emptyText={`No recorded WayPoint CRN or requirement checks yet.`}
            />
          )}
        </>
      )}

      {/* ================== GITHUB SPACE (LIVE DATA) ================== */}
      {toolId === "github" && (
        <>
          <div className="tool-space-filters">
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              {(
                [
                  { id: "pulls", label: `Pull Requests (${github.pulls.items.length})` },
                  { id: "issues", label: `Issues (${github.issues.items.length})` },
                  { id: "actions", label: `Actions (${github.runs.items.length})` },
                  { id: "activity", label: `Notifications (${github.activity.items.length})` },
                  { id: "codeowners", label: `CODEOWNERS (${github.codeowners.items.length})` },
                  { id: "history", label: `Your Activity (${githubHistory.length})` },
                ] as const
              ).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`filter-pill ${ghTab === t.id ? "active" : ""}`}
                  style={{ padding: "5px 12px", fontSize: 12 }}
                  onClick={() => setGhTab(t.id)}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <div className="row" style={{ gap: 6, alignItems: "center" }}>
              <button type="button" className="btn" style={{ fontSize: 12 }} onClick={() => workbench.open({ kind: "new_issue" })}>
                New issue
              </button>
              <button type="button" className="btn btn-primary" style={{ fontSize: 12 }} onClick={() => workbench.open({ kind: "fix" })}>
                Fix in a PR
              </button>
              <span className="muted" style={{ fontSize: 12 }}>
                {github.pulls.configured ? (
                  <>
                    Live from <span className="mono">{github.pulls.repo}</span>
                  </>
                ) : (
                  "GitHub not connected"
                )}
              </span>
            </div>
          </div>
          {workbench.element}

          {ghTab === "pulls" &&
            (github.pulls.items.length === 0 ? (
              <div className="muted" style={{ padding: 12 }}>{githubEmptyText(github.pulls, "open pull requests")}</div>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>PR</th>
                      <th>Title</th>
                      <th>Branch</th>
                      <th>Author</th>
                      <th>Updated</th>
                      <th>Status</th>
                      <th>Deterministic checks</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {github.pulls.items.map((p) => {
                      const chk = prChecks[p.number];
                      return (
                        <tr key={p.number}>
                          <td className="mono">
                            <a href={p.html_url ?? undefined} target="_blank" rel="noreferrer">
                              <b>#{p.number}</b>
                            </a>
                          </td>
                          <td>
                            <b>{p.title}</b>
                            {p.labels.length > 0 && (
                              <div className="muted" style={{ fontSize: 11.5 }}>{p.labels.join(", ")}</div>
                            )}
                          </td>
                          <td className="mono" style={{ fontSize: 11.5 }}>
                            {p.head_ref} → {p.base_ref}
                          </td>
                          <td className="mono" style={{ fontSize: 11.5 }}>{p.author}</td>
                          <td className="muted mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{p.updated_at}</td>
                          <td>
                            <span className={`badge ${pullBadge(p).cls}`}>{pullBadge(p).label}</span>
                          </td>
                          <td style={{ fontSize: 11.5 }}>
                            {chk === "running" ? (
                              <span className="muted">Running…</span>
                            ) : chk && "error" in chk ? (
                              <span className="badge bad">{chk.error}</span>
                            ) : chk ? (
                              <div style={{ display: "grid", gap: 3 }}>
                                {chk.checks.map((c) => (
                                  <span key={c.name} className={`badge ${c.ok ? "ok" : "bad"}`} title={c.detail}>
                                    {c.ok ? "✔" : "✘"} {c.name}
                                  </span>
                                ))}
                                {chk.status_posted && !chk.status_posted.ok && (
                                  <span className="muted">Status not posted: {chk.status_posted.error}</span>
                                )}
                              </div>
                            ) : (
                              <button
                                type="button"
                                className="filter-pill"
                                style={{ padding: "2px 8px", fontSize: 11 }}
                                onClick={() => handleRunPrChecks(p.number)}
                              >
                                Run checks
                              </button>
                            )}
                          </td>
                          <td>
                            <button type="button" className="btn btn-primary" style={{ fontSize: 11.5, padding: "3px 10px" }} onClick={() => workbench.open({ kind: "pr", number: p.number })}>
                              Work on it
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ))}

          {ghTab === "issues" &&
            (github.issues.items.length === 0 ? (
              <div className="muted" style={{ padding: 12 }}>{githubEmptyText(github.issues, "open issues")}</div>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Issue</th>
                      <th>Title</th>
                      <th>Labels</th>
                      <th>Author</th>
                      <th>Comments</th>
                      <th>Updated</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {github.issues.items.map((iss) => (
                      <tr key={iss.number}>
                        <td className="mono">
                          <a href={iss.html_url ?? undefined} target="_blank" rel="noreferrer">
                            <b>#{iss.number}</b>
                          </a>
                        </td>
                        <td>
                          <b>{iss.title}</b>
                        </td>
                        <td style={{ fontSize: 11.5 }}>{iss.labels.join(", ")}</td>
                        <td className="mono" style={{ fontSize: 11.5 }}>{iss.author}</td>
                        <td>{iss.comments}</td>
                        <td className="muted mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{iss.updated_at}</td>
                        <td>
                          <button type="button" className="btn btn-primary" style={{ fontSize: 11.5, padding: "3px 10px" }} onClick={() => workbench.open({ kind: "issue", issue: iss })}>
                            Work on it
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}

          {ghTab === "actions" &&
            (github.runs.items.length === 0 ? (
              <div className="muted" style={{ padding: 12 }}>{githubEmptyText(github.runs, "GitHub Actions runs")}</div>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Run</th>
                      <th>Workflow</th>
                      <th>Event</th>
                      <th>Branch</th>
                      <th>Actor</th>
                      <th>Updated</th>
                      <th>Result</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {github.runs.items.map((r) => (
                      <tr key={r.id}>
                        <td className="mono">
                          <a href={r.html_url ?? undefined} target="_blank" rel="noreferrer">
                            <b>#{r.run_number}</b>
                          </a>
                        </td>
                        <td>
                          <b>{r.name}</b>
                          <div className="muted mono" style={{ fontSize: 11 }}>{r.workflow_path}</div>
                        </td>
                        <td>{r.event}</td>
                        <td className="mono" style={{ fontSize: 11.5 }}>{r.branch}</td>
                        <td className="mono" style={{ fontSize: 11.5 }}>{r.actor}</td>
                        <td className="muted mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{r.updated_at}</td>
                        <td>
                          <span className={`badge ${runBadge(r).cls}`}>{runBadge(r).label}</span>
                        </td>
                        <td>
                          <button
                            type="button"
                            className={`btn ${r.conclusion === "failure" ? "btn-primary" : ""}`}
                            style={{ fontSize: 11.5, padding: "3px 10px" }}
                            onClick={() => workbench.open({ kind: "run", runId: r.id })}
                          >
                            {r.conclusion === "failure" ? "Diagnose & fix" : "Open"}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}

          {ghTab === "activity" &&
            (github.activity.items.length === 0 ? (
              <div className="muted" style={{ padding: 12 }}>{githubEmptyText(github.activity, "recent activity")}</div>
            ) : (
              <div className="table-scroll">
                <div className="muted" style={{ fontSize: 12, padding: "4px 2px" }}>
                  {github.activity.source === "notifications"
                    ? "Your GitHub notifications for this repository."
                    : "Repository activity stream (this token cannot read account notifications)."}
                </div>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>When</th>
                      <th>Kind</th>
                      <th>Detail</th>
                      <th>By / Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {github.activity.items.map((a) => (
                      <tr key={a.id}>
                        <td className="muted mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{a.updated_at}</td>
                        <td>
                          <span className="badge">{a.kind}</span>
                        </td>
                        <td>{a.title}</td>
                        <td className="mono" style={{ fontSize: 11.5 }}>{a.actor || a.reason || ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}

          {ghTab === "codeowners" &&
            (github.codeowners.items.length === 0 ? (
              <div className="muted" style={{ padding: 12 }}>
                {github.codeowners.error ||
                  (github.codeowners.configured
                    ? `No CODEOWNERS file in ${github.codeowners.repo}.`
                    : githubEmptyText(github.codeowners, "CODEOWNERS rules"))}
              </div>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Path pattern</th>
                      <th>Owners</th>
                    </tr>
                  </thead>
                  <tbody>
                    {github.codeowners.items.map((rule) => (
                      <tr key={rule.pattern}>
                        <td className="mono">
                          <b>{rule.pattern}</b>
                        </td>
                        <td className="mono" style={{ fontSize: 11.5 }}>{rule.owners.join(" ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}

          {ghTab === "history" && (
            <ToolHistoryTable items={githubHistory} emptyText={`No recorded GitHub actions yet.`} />
          )}
        </>
      )}
    </div>
  );
}
