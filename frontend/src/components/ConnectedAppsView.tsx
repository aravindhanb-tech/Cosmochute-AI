"use client";
import { useState } from "react";
import { apiGet, apiPost, fileHref } from "@/lib/api";
import type {
  ApprovalDoc,
  CalendarMeeting,
  GitIssue,
  MergeRequest,
  RegisterRow,
  RoleUser,
  TeamMember,
  TeamsCard,
  ToolConnection,
  TrackedParameter,
  WaypointCR,
  WaypointMilestone,
  WorkflowRecord,
} from "@/lib/types";
import { ToolAppIcon } from "./AppIcons";

export function ConnectedAppsView({
  actor,
  tools,
  workflows,
  selectedTool,
  viewMode,
  onSelectTool,
  onViewModeChange,
  onToggleConnect,
  onOpenWorkflow,
  onCreateAppWorkflow,
  onAskPrompt,
  teamDirectory,
  meetings,
  milestones,
  crs,
  docs,
  parameters,
  teamsCards,
  registerRows,
  mrs,
  issues,
  repo,
  onStateChanged,
}: {
  actor: RoleUser;
  tools: ToolConnection[];
  workflows: WorkflowRecord[];
  selectedTool: string;
  viewMode: "hub" | "app";
  onSelectTool: (id: string) => void;
  onViewModeChange: (mode: "hub" | "app") => void;
  onToggleConnect: (toolId: string, nextConnected: boolean) => Promise<void>;
  onOpenWorkflow: (wfId: string) => void;
  onCreateAppWorkflow: (toolId: string) => Promise<void>;
  onAskPrompt: (prompt: string) => void;
  teamDirectory: TeamMember[];
  meetings: CalendarMeeting[];
  milestones: WaypointMilestone[];
  crs: WaypointCR[];
  docs: ApprovalDoc[];
  parameters: TrackedParameter[];
  teamsCards: TeamsCard[];
  registerRows: RegisterRow[];
  mrs: MergeRequest[];
  issues: GitIssue[];
  repo: Record<string, string>;
  onStateChanged: () => void;
}) {
  const [busyTool, setBusyTool] = useState<string | null>(null);
  const [commentMap, setCommentMap] = useState<Record<string, string>>({});
  const [teamsMsg, setTeamsMsg] = useState("");
  const [actionMsg, setActionMsg] = useState("");
  const [actionErr, setActionErr] = useState("");
  const [m365Section, setM365Section] = useState<string>("All");
  const [newCallTitle, setNewCallTitle] = useState("");
  const [newCallTime, setNewCallTime] = useState("Today · Anytime");
  const [bookingBusy, setBookingBusy] = useState(false);

  // Direct in-app Microsoft 365 Word Editor state
  const [wordDocId, setWordDocId] = useState("KR-ICD-MECH-001");
  const [wordRev, setWordRev] = useState("D");
  const [wordTitle, setWordTitle] = useState("Mechanical Interface Control Document");
  const [wordBody, setWordBody] = useState("1. Engineering Updates\nFastener torque F-25 updated per thermal housing review.\nReview required with @system1 and @ai.");
  const [wordAccess, setWordAccess] = useState("general");
  const [wordMentions, setWordMentions] = useState<string[]>([]);
  const [wordBusy, setWordBusy] = useState(false);
  const [wordLoadedBy, setWordLoadedBy] = useState("");

  async function handleOpenWordEditor(r: RegisterRow) {
    setActionErr("");
    setActionMsg("");
    try {
      const data = await apiGet<{
        doc_id: string;
        revision: string;
        title: string;
        access_group: string;
        released_by?: string;
        released_by_handle?: string;
        body_text: string;
      }>(`/api/m365/doc?doc_id=${encodeURIComponent(r.doc_id)}&revision=${encodeURIComponent(r.revision)}`, actor.user_id);
      setWordDocId(data.doc_id);
      setWordRev(data.revision);
      setWordTitle(data.title);
      setWordAccess(data.access_group || "general");
      setWordBody(data.body_text);
      setWordLoadedBy(data.released_by ? `${data.released_by} (${data.released_by_handle || ""})` : "");
      setM365Section("Word Editor");
    } catch (err) {
      setActionErr(err instanceof Error ? err.message : "Could not open document in Word editor");
    }
  }

  async function handleSaveWordDoc(routeApproval: boolean) {
    if (!wordDocId.trim() || !wordRev.trim() || wordBusy) return;
    setWordBusy(true);
    setActionErr("");
    setActionMsg("");
    try {
      const res = await apiPost<{ ok: boolean; mode: string; released_by: string }>("/api/m365/doc/save", {
        user: actor.user_id,
        doc_id: wordDocId.trim(),
        revision: wordRev.trim(),
        title: wordTitle.trim() || wordDocId.trim(),
        body_text: wordBody,
        data_class: wordAccess,
        route_approval: routeApproval,
        mentioned_handles: wordMentions,
      });
      setActionMsg(
        routeApproval
          ? `Submitted ${wordDocId} Rev ${wordRev} from Word editor into approval queue (${res.released_by}).`
          : `Saved ${wordDocId} Rev ${wordRev}.docx directly in Microsoft 365 & synced across connected tools (${res.released_by}).`
      );
      onStateChanged();
    } catch (err) {
      setActionErr(err instanceof Error ? err.message : "Failed to save Word document");
    } finally {
      setWordBusy(false);
    }
  }

  function toggleWordMention(handle: string) {
    setWordMentions((prev) => (prev.includes(handle) ? prev.filter((x) => x !== handle) : [...prev, handle]));
  }

  async function handleBookM365Call(e: React.FormEvent) {
    e.preventDefault();
    if (!newCallTitle.trim() || bookingBusy) return;
    setBookingBusy(true);
    setActionErr("");
    try {
      await apiPost("/api/calendar/book", {
        user: actor.user_id,
        title: newCallTitle.trim(),
        meeting_time: newCallTime.trim() || "Anytime",
        day_scope: "Today",
      });
      setNewCallTitle("");
      setActionMsg("Call booked and meeting brief prepared automatically.");
      onStateChanged();
    } catch (err) {
      setActionErr(err instanceof Error ? err.message : "Failed to book call");
    } finally {
      setBookingBusy(false);
    }
  }

  // M365 SharePoint draft upload state (clean upload without milestone clutter)
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [docId, setDocId] = useState("KR-ICD-MECH-001");
  const [revision, setRevision] = useState("D");
  const [uploadTitle, setUploadTitle] = useState("Mechanical Interface Control Document");
  const [dataClass, setDataClass] = useState("general");

  // GitLab quick MR state
  const repoFiles = Object.keys(repo);
  const [selectedFile, setSelectedFile] = useState(repoFiles[0] || "config/torque_table.yaml");
  const [content, setContent] = useState((repo[repoFiles[0] || "config/torque_table.yaml"] || "").replace("F-25: 6.0", "F-25: 6.5"));
  const [branch, setBranch] = useState("fix/f25-torque-rev-d");
  const [mrTitle, setMrTitle] = useState("Update F-25 torque to 6.5 Nm per ICD Rev D");
  const [mrDesc, setMrDesc] = useState("Requirement KR-MECH-005 · Document KR-ICD-MECH-001 Rev D");

  // Active company tools only
  const coreTools = tools.filter((t) => t.builtin !== false);
  const activeTool = coreTools.find((t) => t.tool_id === selectedTool) || coreTools[0];

  async function handleConnectToggle(t: ToolConnection) {
    setBusyTool(t.tool_id);
    setActionErr("");
    setActionMsg("");
    try {
      await onToggleConnect(t.tool_id, !t.connected);
      setActionMsg(
        !t.connected
          ? `Connected ${t.name} automatically with ${actor.email || actor.user_id}.`
          : `Disconnected ${t.name}.`
      );
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Connection update failed");
    } finally {
      setBusyTool(null);
    }
  }

  async function postTeamsUpdate(e: React.FormEvent) {
    e.preventDefault();
    if (!teamsMsg.trim()) return;
    setActionErr("");
    setActionMsg("");
    try {
      await apiPost("/api/teams/post", { user: actor.user_id, message: teamsMsg });
      setTeamsMsg("");
      setActionMsg("Posted message to Microsoft Teams channel.");
      onStateChanged();
    } catch (err) {
      setActionErr(err instanceof Error ? err.message : "Failed to post message");
    }
  }

  async function handleM365Upload() {
    if (!uploadFile) {
      setActionErr("Select a .docx or .pdf document first.");
      return;
    }
    setActionErr("");
    setActionMsg("");
    try {
      const b64 = await new Promise<string>((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
        reader.readAsDataURL(uploadFile);
      });
      await apiPost("/api/upload", {
        user: actor.user_id,
        filename: uploadFile.name,
        data: b64,
        doc_id: docId,
        revision,
        data_class: dataClass,
        title: uploadTitle,
      });
      setUploadFile(null);
      setActionMsg(`Uploaded ${uploadFile.name} to Microsoft 365 / SharePoint workflow.`);
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Upload failed");
    }
  }

  async function inspectDoc(id: string) {
    setActionErr("");
    try {
      await apiPost("/api/approvals/inspect", { user: actor.user_id, id });
      setActionMsg(`Inspected revision diff for ${id}.`);
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Failed to inspect diff");
    }
  }

  async function decideDoc(id: string, action: "approve" | "reject") {
    setActionErr("");
    setActionMsg("");
    try {
      await apiPost("/api/decide", {
        user: actor.user_id,
        id,
        action,
        comment: commentMap[id] || "",
      });
      setActionMsg(`Document ${id} ${action === "approve" ? "approved" : "rejected"}.`);
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Action failed");
    }
  }

  async function inspectCr(crId: string) {
    setActionErr("");
    try {
      await apiPost("/api/waypoint/inspect", { user: actor.user_id, cr_id: crId });
      setActionMsg(`Inspected WayPoint diff for ${crId}.`);
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Failed to inspect CR");
    }
  }

  async function decideCr(crId: string, action: "approve" | "reject") {
    setActionErr("");
    setActionMsg("");
    try {
      await apiPost("/api/waypoint/decide", {
        user: actor.user_id,
        cr_id: crId,
        action,
        comment: commentMap[crId] || "",
      });
      setActionMsg(`WayPoint ${crId} ${action === "approve" ? "approved & committed" : "rejected"}.`);
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Decision failed");
    }
  }

  async function openMr() {
    setActionErr("");
    setActionMsg("");
    try {
      await apiPost("/api/mrs", {
        user: actor.user_id,
        branch,
        title: mrTitle,
        description: mrDesc,
        changes: { [selectedFile]: content },
      });
      setActionMsg("Merge request opened in GitLab.");
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Failed to open MR");
    }
  }

  async function mrAction(kind: "approve" | "merge", id: string) {
    setActionErr("");
    setActionMsg("");
    try {
      await apiPost(`/api/mrs/${kind}`, { user: actor.user_id, id });
      setActionMsg(`Merge request ${id} ${kind === "approve" ? "approved" : "merged"}.`);
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "MR action failed");
    }
  }

  if (viewMode === "hub") {
    return (
      <div>
        <div className="between" style={{ marginBottom: 14 }}>
          <div>
            <h2 style={{ margin: "0 0 2px", fontSize: 18 }}>Connected Tools &amp; Workspaces</h2>
            <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>
              Connected automatically to <span className="mono">{actor.email || actor.user_id}</span>. Select any tool to open its dedicated space.
            </p>
          </div>
          <span className="badge ok">
            {coreTools.filter((t) => t.connected).length} / {coreTools.length} Connected
          </span>
        </div>

        {actionErr && <div className="badge bad" style={{ padding: "8px 10px", marginBottom: 10 }}>{actionErr}</div>}
        {actionMsg && <div className="badge ok" style={{ padding: "8px 10px", marginBottom: 10 }}>{actionMsg}</div>}

        <div className="grid-2" style={{ gap: 12 }}>
          {coreTools.map((t) => (
            <div
              key={t.tool_id}
              className="tool-app-card"
              onClick={() => {
                onSelectTool(t.tool_id);
                onViewModeChange("app");
              }}
              role="button"
              tabIndex={0}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  onSelectTool(t.tool_id);
                  onViewModeChange("app");
                }
              }}
            >
              <div className="between" style={{ marginBottom: 6 }}>
                <div className="row" style={{ gap: 9 }}>
                  <ToolAppIcon id={t.tool_id} size={24} />
                  <div>
                    <div style={{ fontWeight: 600, fontSize: 14 }}>{t.name}</div>
                    <div className="muted" style={{ fontSize: 11.5 }}>{t.subtitle}</div>
                  </div>
                </div>
                <span className={`badge ${t.connected ? "ok" : ""}`}>
                  {t.connected ? "Connected" : "Not connected"}
                </span>
              </div>

              <p className="muted" style={{ fontSize: 12.5, margin: "6px 0 8px", lineHeight: 1.45 }}>
                {t.description}
              </p>

              {t.options && t.options.length > 0 && (
                <div>
                  <div className="muted" style={{ fontSize: 11, fontWeight: 600 }}>Available inside</div>
                  <div className="tool-hub-options">
                    {t.options.map((opt) => (
                      <span key={opt} className="tool-option-pill">{opt}</span>
                    ))}
                  </div>
                </div>
              )}

              <div className="between" style={{ marginTop: 12, paddingTop: 10, borderTop: "1px solid var(--line)" }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  style={{ fontSize: 12, padding: "5px 11px" }}
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectTool(t.tool_id);
                    onViewModeChange("app");
                  }}
                >
                  Open space →
                </button>
                <button
                  type="button"
                  className={`btn ${t.connected ? "" : "btn-ok"}`}
                  style={{ fontSize: 11.5, padding: "4px 9px" }}
                  disabled={busyTool === t.tool_id}
                  onClick={(e) => {
                    e.stopPropagation();
                    handleConnectToggle(t);
                  }}
                >
                  {busyTool === t.tool_id ? "..." : t.connected ? "Disconnect" : "Connect"}
                </button>
              </div>
            </div>
          ))}
        </div>

        {/* Connected Organization @Users Directory (All 7 System Accounts) */}
        {teamDirectory.length > 0 && (
          <div className="card" style={{ marginTop: 14, marginBottom: 0 }}>
            <div className="between" style={{ marginBottom: 8 }}>
              <div>
                <h4 style={{ margin: 0, fontSize: 14 }}>Connected Organization Accounts ({teamDirectory.length} Users)</h4>
                <div className="muted" style={{ fontSize: 12 }}>
                  Every account is synced with its role permissions across Microsoft 365, Teams, WayPoint, and GitLab. Tag any teammate with <span className="mono">@handle</span>.
                </div>
              </div>
              <span className="badge ok">All {teamDirectory.length} Active</span>
            </div>
            <div className="grid-2" style={{ gap: 8 }}>
              {teamDirectory.map((tm) => (
                <div key={tm.user_id} className="between" style={{ padding: "8px 10px", borderRadius: 8, border: "1px solid var(--line)", background: "var(--bg-subtle)" }}>
                  <div style={{ minWidth: 0 }}>
                    <div className="row" style={{ gap: 6 }}>
                      <span className="badge ok mono">{tm.handle}</span>
                      <b style={{ fontSize: 12.5 }}>{tm.role}</b>
                    </div>
                    <div className="muted mono" style={{ fontSize: 11, marginTop: 2 }}>
                      {tm.email} · {tm.team_space_label}
                    </div>
                  </div>
                  <span className="badge">{tm.waypoint_role}</span>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div>
      {/* Dedicated Single-Tool Space Header */}
      <div className="tool-space-bar">
        <div className="row" style={{ gap: 10 }}>
          <button
            type="button"
            className="btn"
            style={{ fontSize: 12, padding: "5px 10px" }}
            onClick={() => onViewModeChange("hub")}
          >
            ← All Tools
          </button>
          {activeTool && (
            <div className="row" style={{ gap: 8 }}>
              <ToolAppIcon id={activeTool.tool_id} size={22} />
              <div>
                <div style={{ fontWeight: 700, fontSize: 15.5 }}>{activeTool.name}</div>
                <div className="muted mono" style={{ fontSize: 11 }}>
                  {activeTool.account_email} · {activeTool.entra_role}
                </div>
              </div>
            </div>
          )}
        </div>

        <div className="tool-switcher-pills">
          {coreTools.map((t) => (
            <button
              key={t.tool_id}
              type="button"
              className={`tool-option-pill btn-mode ${activeTool?.tool_id === t.tool_id ? "active" : ""}`}
              onClick={() => {
                onSelectTool(t.tool_id);
                setM365Section("All");
              }}
            >
              <ToolAppIcon id={t.tool_id} size={13} />
              <span>{t.tool_id === "m365" ? "Microsoft 365" : t.name.replace("Microsoft ", "")}</span>
            </button>
          ))}
          {activeTool && (
            <button
              type="button"
              className={`btn ${activeTool.connected ? "" : "btn-primary"}`}
              style={{ fontSize: 11.5, padding: "4px 9px" }}
              disabled={busyTool === activeTool.tool_id}
              onClick={() => handleConnectToggle(activeTool)}
            >
              {busyTool === activeTool.tool_id ? "..." : activeTool.connected ? "Disconnect" : "Connect"}
            </button>
          )}
        </div>
      </div>

      {/* Explicit Options Inside Active Tool */}
      {activeTool && activeTool.connected && activeTool.options && activeTool.options.length > 0 && (
        <div className="row" style={{ gap: 6, marginBottom: 12, flexWrap: "wrap" }}>
          <span className="muted" style={{ fontSize: 11.5, fontWeight: 600 }}>Available options:</span>
          {activeTool.tool_id === "m365" ? (
            ["All", ...activeTool.options].map((opt) => (
              <button
                key={opt}
                type="button"
                className={`tool-option-pill btn-mode ${m365Section === opt ? "active" : ""}`}
                onClick={() => setM365Section(opt)}
              >
                {opt}
              </button>
            ))
          ) : (
            activeTool.options.map((opt) => (
              <span key={opt} className="tool-option-pill">{opt}</span>
            ))
          )}
        </div>
      )}

      {actionErr && <div className="badge bad" style={{ padding: "8px 10px", marginBottom: 10 }}>{actionErr}</div>}
      {actionMsg && <div className="badge ok" style={{ padding: "8px 10px", marginBottom: 10 }}>{actionMsg}</div>}

      {/* Manual Live App Workspace */}
      {activeTool && !activeTool.connected && (
        <div className="card" style={{ textAlign: "center", padding: "32px 20px" }}>
          <div style={{ display: "inline-flex", marginBottom: 10 }}>
            <ToolAppIcon id={activeTool.tool_id} size={34} />
          </div>
          <h3 style={{ margin: "0 0 6px", fontSize: 16 }}>Connect {activeTool.name}</h3>
          <p className="muted" style={{ maxWidth: 460, margin: "0 auto 14px", fontSize: 13 }}>
            {activeTool.description}
          </p>
          <p className="muted" style={{ fontSize: 12, marginBottom: 16 }}>
            Automatically links with your signed-in account <span className="mono">{actor.email || actor.user_id}</span> ({actor.entra_role}).
          </p>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busyTool === activeTool.tool_id}
            onClick={() => handleConnectToggle(activeTool)}
          >
            Connect {activeTool.name} using login credentials
          </button>
        </div>
      )}

      {activeTool && activeTool.connected && activeTool.tool_id === "m365" && (
        <div className="connected-workspace">
          {(m365Section === "All" || m365Section === "Calendar & Meetings") && (
            <div className="card">
              <div className="between" style={{ marginBottom: 8 }}>
                <h4 style={{ margin: 0 }}>Calendar &amp; Booked Calls ({meetings.length})</h4>
                <span className="badge ok">24/7 Always-On Calendar</span>
              </div>
              <form onSubmit={handleBookM365Call} className="row" style={{ gap: 6, marginBottom: 10 }}>
                <input
                  className="input"
                  style={{ flex: 1, minWidth: 160 }}
                  placeholder="Book a call anytime (e.g. Thermal Margin Review)..."
                  value={newCallTitle}
                  onChange={(e) => setNewCallTitle(e.target.value)}
                />
                <input
                  className="input"
                  style={{ width: 140 }}
                  placeholder="Time / Day"
                  value={newCallTime}
                  onChange={(e) => setNewCallTime(e.target.value)}
                />
                <button type="submit" className="btn btn-primary" disabled={bookingBusy}>
                  {bookingBusy ? "Booking..." : "+ Book & Auto-Prep"}
                </button>
              </form>
              {meetings.length === 0 ? (
                <div className="muted" style={{ fontSize: 12.5 }}>No scheduled meetings in your scope today.</div>
              ) : (
                <div style={{ display: "grid", gap: 8 }}>
                  {meetings.map((m) => (
                    <div key={m.meeting_id} className="meeting-row">
                      <div className="between">
                        <div className="row" style={{ gap: 8 }}>
                          <span className="badge mono">{m.time}</span>
                          <b style={{ fontSize: 13 }}>{m.title}</b>
                        </div>
                        <span className="badge">{m.platform}</span>
                      </div>
                      <div className="muted" style={{ fontSize: 12 }}>
                        Organizer: {m.organizer} · {m.prep_note}
                      </div>
                      <div>
                        <button
                          type="button"
                          className="btn"
                          style={{ fontSize: 11.5, padding: "3px 9px" }}
                          onClick={() => onAskPrompt(m.prep_prompt)}
                        >
                          Prep brief in Chat →
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {(m365Section === "All" || m365Section === "Word Editor") && (
            <div className="card">
              <div className="between" style={{ marginBottom: 8 }}>
                <div>
                  <h4 style={{ margin: 0 }}>Microsoft 365 Word Editor (.docx)</h4>
                  <div className="muted" style={{ fontSize: 12 }}>
                    Edit directly in Word inside CosmoChute — saves live to SharePoint &amp; syncs across Teams, WayPoint, and Audit
                    {wordLoadedBy ? ` · Loaded from ${wordLoadedBy}` : ""}.
                  </div>
                </div>
                <button
                  type="button"
                  className="btn"
                  style={{ fontSize: 11.5 }}
                  onClick={() => {
                    setWordDocId("KR-ICD-MECH-002");
                    setWordRev("A");
                    setWordTitle("New Engineering Technical Note");
                    setWordBody("1. Summary\nWrite specification updates directly in Word here.\n");
                    setWordLoadedBy("");
                  }}
                >
                  + New Word Doc
                </button>
              </div>
              <div className="grid-2" style={{ gap: 8, marginBottom: 8 }}>
                <input className="input" placeholder="Document ID (e.g. KR-ICD-MECH-001)" value={wordDocId} onChange={(e) => setWordDocId(e.target.value)} />
                <div className="row" style={{ gap: 6 }}>
                  <input className="input" style={{ width: 90 }} placeholder="Rev" value={wordRev} onChange={(e) => setWordRev(e.target.value)} />
                  <select className="select" style={{ flex: 1 }} value={wordAccess} onChange={(e) => setWordAccess(e.target.value)}>
                    <option value="general">general access</option>
                    <option value="restricted">restricted access</option>
                  </select>
                </div>
              </div>
              <input className="input" style={{ marginBottom: 8 }} placeholder="Document Title" value={wordTitle} onChange={(e) => setWordTitle(e.target.value)} />
              <textarea
                className="textarea"
                rows={6}
                placeholder="Write or edit Word (.docx) document paragraphs here..."
                value={wordBody}
                onChange={(e) => setWordBody(e.target.value)}
              />
              {teamDirectory.length > 0 && (
                <div className="row" style={{ gap: 5, flexWrap: "wrap", marginTop: 8 }}>
                  <span className="muted" style={{ fontSize: 11.5, fontWeight: 600 }}>Notify @user:</span>
                  {teamDirectory.map((tm) => {
                    const active = wordMentions.includes(tm.handle);
                    return (
                      <button
                        key={tm.user_id}
                        type="button"
                        className={`tool-option-pill btn-mode ${active ? "active" : ""}`}
                        onClick={() => toggleWordMention(tm.handle)}
                        title={`${tm.role} (${tm.email})`}
                      >
                        {tm.handle}
                      </button>
                    );
                  })}
                </div>
              )}
              <div className="row" style={{ gap: 8, marginTop: 10 }}>
                <button type="button" className="btn btn-primary" disabled={wordBusy} onClick={() => handleSaveWordDoc(false)}>
                  {wordBusy ? "Saving..." : "Save directly to Microsoft 365"}
                </button>
                <button type="button" className="btn" disabled={wordBusy} onClick={() => handleSaveWordDoc(true)}>
                  Submit as Revision for Approval
                </button>
              </div>
            </div>
          )}

          {(m365Section === "All" || m365Section === "Pending Approvals") && docs.length > 0 && (
            <div className="card">
              <h4 style={{ marginTop: 0, marginBottom: 8 }}>Document Approvals ({docs.length})</h4>
              {docs.map((d) => (
                <div key={d.id} className="card" style={{ marginBottom: 8 }}>
                  <div className="between">
                    <b>{d.doc_id} Rev {d.revision} · {d.title}</b>
                    <span className={`badge ${d.status === "Released" ? "ok" : d.status === "Rejected" ? "bad" : "warn"}`}>
                      {d.status}
                    </span>
                  </div>
                  <div className="row" style={{ margin: "8px 0" }}>
                    {d.stages.map((s, idx) => (
                      <span key={s.name} className={`badge ${s.decision === "Approved" ? "ok" : s.decision === "Rejected" ? "bad" : idx === d.stage && d.status === "Pending" ? "warn" : ""}`}>
                        {idx + 1}. {s.name}: {s.decision || (idx === d.stage && d.status === "Pending" ? "Awaiting" : "Queued")}
                      </span>
                    ))}
                  </div>
                  <ul style={{ margin: "0 0 8px 18px", padding: 0, fontSize: 12.5 }}>
                    {d.summary.map((item, i) => <li key={i}>{item}</li>)}
                  </ul>
                  <div className="row">
                    <a className="btn" href={fileHref(d.file, actor.user_id)} target="_blank" rel="noreferrer">Open File</a>
                    {d.status === "Pending" && (
                      <>
                        <button className="btn" onClick={() => inspectDoc(d.id)}>Inspect Diff</button>
                        <input
                          className="input"
                          style={{ maxWidth: 210 }}
                          placeholder="Review note..."
                          value={commentMap[d.id] || ""}
                          onChange={(e) => setCommentMap({ ...commentMap, [d.id]: e.target.value })}
                        />
                        <button className="btn btn-ok" onClick={() => decideDoc(d.id, "approve")}>Approve Stage</button>
                        <button className="btn btn-bad" onClick={() => decideDoc(d.id, "reject")}>Reject</button>
                      </>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}

          {(m365Section === "All" || m365Section === "Document Library") && (
            <div className="card">
              <div className="between" style={{ marginBottom: 8 }}>
                <h4 style={{ margin: 0 }}>Released Document Library</h4>
                <button
                  type="button"
                  className="btn"
                  style={{ fontSize: 11.5 }}
                  onClick={() => setM365Section("Word Editor")}
                >
                  + Create / Edit in Word
                </button>
              </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Doc ID</th>
                      <th>Title</th>
                      <th>Rev</th>
                      <th>Status</th>
                      <th>Released / Updated By</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {registerRows.map((r) => (
                      <tr key={`${r.doc_id}-${r.revision}`}>
                        <td className="mono" style={{ whiteSpace: "nowrap" }}>{r.doc_id}</td>
                        <td>{r.title}</td>
                        <td style={{ whiteSpace: "nowrap" }}>{r.revision}</td>
                        <td style={{ whiteSpace: "nowrap" }}><span className={`badge ${r.status === "Released" ? "ok" : ""}`}>{r.status}</span></td>
                        <td style={{ whiteSpace: "nowrap", fontSize: 12 }}>
                          <span className="badge mono" style={{ marginRight: 5 }}>{r.released_by_handle || "@ai"}</span>
                          <span className="muted">{r.released_by || "Systems / AI Engineer"}</span>
                        </td>
                        <td style={{ whiteSpace: "nowrap" }}>
                          <div className="row" style={{ gap: 6 }}>
                            <button
                              type="button"
                              className="btn"
                              style={{ fontSize: 11, padding: "3px 8px" }}
                              onClick={() => handleOpenWordEditor(r)}
                            >
                              Edit in Word
                            </button>
                            <a href={fileHref(r.file, actor.user_id)} target="_blank" rel="noreferrer">Open</a>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {(m365Section === "All" || m365Section === "Upload Draft") && (
            <div className="card" style={{ marginBottom: 0 }}>
              <h4 style={{ marginTop: 0, marginBottom: 8 }}>Upload Revision to SharePoint</h4>
              <input type="file" accept=".pdf,.docx" onChange={(e) => setUploadFile(e.target.files?.[0] || null)} />
              <div className="grid-2" style={{ marginTop: 8 }}>
                <input className="input" placeholder="Document ID" value={docId} onChange={(e) => setDocId(e.target.value)} />
                <input className="input" placeholder="Rev (e.g. D)" value={revision} onChange={(e) => setRevision(e.target.value)} />
              </div>
              <input className="input" style={{ marginTop: 8 }} placeholder="Title" value={uploadTitle} onChange={(e) => setUploadTitle(e.target.value)} />
              <select className="select" style={{ marginTop: 8 }} value={dataClass} onChange={(e) => setDataClass(e.target.value)}>
                <option value="general">general</option>
                <option value="restricted">restricted</option>
              </select>
              <button className="btn btn-primary" style={{ marginTop: 10 }} onClick={handleM365Upload}>
                Upload &amp; Route Revision
              </button>
            </div>
          )}
        </div>
      )}

      {activeTool && activeTool.connected && activeTool.tool_id === "teams" && (
        <div className="connected-workspace">
          <div className="between" style={{ marginBottom: 12 }}>
            <div className="row" style={{ gap: 8 }}>
              <ToolAppIcon id="teams" size={20} />
              <div>
                <div style={{ fontWeight: 700, fontSize: 15 }}>Inside Microsoft Teams · {actor.team_space_label}</div>
                <div className="muted mono" style={{ fontSize: 11.5 }}>
                  Connected as {activeTool.account_email}
                </div>
              </div>
            </div>
            <span className="badge ok">{teamsCards.length} Messages</span>
          </div>

          <form onSubmit={postTeamsUpdate} style={{ marginBottom: 12 }}>
            <div className="row" style={{ gap: 8 }}>
              <input
                className="input"
                style={{ flex: 1 }}
                placeholder={`Post to ${actor.team_space_label} (tag @ai, @system1, @ceo...)`}
                value={teamsMsg}
                onChange={(e) => setTeamsMsg(e.target.value)}
              />
              <button type="submit" className="btn btn-primary">Send to Teams</button>
            </div>
            {teamDirectory.length > 0 && (
              <div className="row" style={{ gap: 5, flexWrap: "wrap", marginTop: 6 }}>
                <span className="muted" style={{ fontSize: 11, fontWeight: 600 }}>Mention @team:</span>
                {teamDirectory.map((tm) => (
                  <button
                    key={tm.user_id}
                    type="button"
                    className="tool-option-pill btn-mode"
                    title={`${tm.role} (${tm.email})`}
                    onClick={() => setTeamsMsg((prev) => (prev ? `${prev.trim()} ${tm.handle} ` : `${tm.handle} `))}
                  >
                    {tm.handle}
                  </button>
                ))}
              </div>
            )}
          </form>

          {teamsCards.length === 0 ? (
            <div className="card muted">No channel cards posted to this Team Space yet. Post an update or run a workflow check.</div>
          ) : (
            teamsCards.map((c) => (
              <div key={c.card_id} className="card" style={{ marginBottom: 8 }}>
                <div className="between">
                  <b>{c.title}</b>
                  <span className="badge">{c.team_space}</span>
                </div>
                <div style={{ marginTop: 4, fontSize: 13 }}>{c.summary}</div>
                <div className="muted mono" style={{ fontSize: 11, marginTop: 4 }}>{c.created_at}</div>
              </div>
            ))
          )}
        </div>
      )}

      {activeTool && activeTool.connected && activeTool.tool_id === "waypoint" && (
        <div className="connected-workspace">
          <div className="between" style={{ marginBottom: 12 }}>
            <div className="row" style={{ gap: 8 }}>
              <ToolAppIcon id="waypoint" size={20} />
              <div>
                <div style={{ fontWeight: 700, fontSize: 15 }}>Inside WayPoint · Engineering Control</div>
                <div className="muted mono" style={{ fontSize: 11.5 }}>
                  {activeTool.account_email} · WayPoint Role: {actor.waypoint_role}
                </div>
              </div>
            </div>
            <span className="badge ok">Connected</span>
          </div>

          <div className="card">
            <h4 style={{ marginTop: 0, marginBottom: 8 }}>Change Requests ({crs.length})</h4>
            {crs.map((cr) => (
              <div key={cr.cr_id} className="card" style={{ marginBottom: 8 }}>
                <div className="between">
                  <b>{cr.cr_id} · {cr.title}</b>
                  <span className={`badge ${cr.status === "Committed" ? "ok" : cr.status === "Rejected" ? "bad" : "warn"}`}>{cr.status}</span>
                </div>
                <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                  Requirement {cr.req_id} · Source {cr.artifact}
                </div>
                <div className="diff-grid">
                  <div className="diff-box base">
                    <b>Baseline</b>
                    <div>{cr.diff.baseline}</div>
                  </div>
                  <div className="diff-box prop">
                    <b>Proposed</b>
                    <div>{cr.diff.proposed}</div>
                  </div>
                </div>
                {cr.status === "Pre-Staged" && (
                  <div className="row">
                    <button className="btn" onClick={() => inspectCr(cr.cr_id)}>
                      1. Inspect Diff {cr.inspected_by ? "✓" : ""}
                    </button>
                    <input
                      className="input"
                      style={{ maxWidth: 200 }}
                      placeholder="Sign-off comment..."
                      value={commentMap[cr.cr_id] || ""}
                      onChange={(e) => setCommentMap({ ...commentMap, [cr.cr_id]: e.target.value })}
                    />
                    <button className="btn btn-ok" disabled={!cr.inspected_by} onClick={() => decideCr(cr.cr_id, "approve")}>
                      2. Approve &amp; Commit
                    </button>
                    <button className="btn btn-bad" onClick={() => decideCr(cr.cr_id, "reject")}>Reject</button>
                  </div>
                )}
              </div>
            ))}
          </div>

          <div className="grid-2">
            <div className="card" style={{ marginBottom: 0 }}>
              <h4 style={{ marginTop: 0, marginBottom: 8 }}>Tracked Engineering Parameters</h4>
              {parameters.map((p) => (
                <div key={p.param_id} className="between" style={{ padding: "5px 0", borderBottom: "1px solid var(--line)", fontSize: 12.5 }}>
                  <span>{p.name}</span>
                  <span className={`badge ${p.status === "Nominal" || p.status === "Committed" ? "ok" : "warn"}`}>
                    {p.current_value} / {p.limit_value} {p.unit} ({p.status})
                  </span>
                </div>
              ))}
            </div>
            <div className="card" style={{ marginBottom: 0 }}>
              <h4 style={{ marginTop: 0, marginBottom: 8 }}>Program Milestones ({milestones.length})</h4>
              {milestones.map((m) => (
                <div key={m.milestone_id} style={{ padding: "6px 0", borderBottom: "1px solid var(--line)" }}>
                  <div className="between">
                    <b style={{ fontSize: 13 }}>{m.title}</b>
                    <span className={`badge ${m.status.includes("Risk") ? "warn" : "ok"}`}>{m.status}</span>
                  </div>
                  <div className="muted" style={{ fontSize: 11.5 }}>{m.milestone_id} · Due {m.due_date}</div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {activeTool && activeTool.connected && activeTool.tool_id === "gitlab" && (
        <div className="connected-workspace">
          <div className="between" style={{ marginBottom: 12 }}>
            <div className="row" style={{ gap: 8 }}>
              <ToolAppIcon id="gitlab" size={20} />
              <div>
                <div style={{ fontWeight: 700, fontSize: 15 }}>Inside GitLab · Kestrel KR-1 Repository</div>
                <div className="muted mono" style={{ fontSize: 11.5 }}>{activeTool.account_email} · main protected</div>
              </div>
            </div>
            <span className="badge ok">{mrs.length} MR(s) · {issues.length} Issue(s)</span>
          </div>

          <div className="grid-2">
            <div className="card" style={{ marginBottom: 0 }}>
              <h4 style={{ marginTop: 0, marginBottom: 8 }}>Open Merge Request</h4>
              <select
                className="select"
                value={selectedFile}
                onChange={(e) => {
                  setSelectedFile(e.target.value);
                  setContent((repo[e.target.value] || "").replace("F-25: 6.0", "F-25: 6.5"));
                }}
              >
                {repoFiles.map((f) => <option key={f}>{f}</option>)}
              </select>
              <textarea className="textarea mono" rows={5} style={{ marginTop: 8 }} value={content} onChange={(e) => setContent(e.target.value)} />
              <input className="input" style={{ marginTop: 8 }} value={branch} onChange={(e) => setBranch(e.target.value)} />
              <input className="input" style={{ marginTop: 8 }} value={mrTitle} onChange={(e) => setMrTitle(e.target.value)} />
              <input className="input" style={{ marginTop: 8 }} value={mrDesc} onChange={(e) => setMrDesc(e.target.value)} />
              <button className="btn btn-primary" style={{ marginTop: 10 }} onClick={openMr}>Create Merge Request</button>
            </div>

            <div className="card" style={{ marginBottom: 0 }}>
              <h4 style={{ marginTop: 0, marginBottom: 8 }}>Merge Requests &amp; Sync Issues</h4>
              {mrs.map((m) => (
                <div key={m.id} className="card" style={{ marginBottom: 8 }}>
                  <div className="between">
                    <b>{m.id} · {m.title}</b>
                    <span className={`badge ${m.status === "Merged" ? "ok" : "warn"}`}>{m.status}</span>
                  </div>
                  <div className="row" style={{ margin: "6px 0" }}>
                    {m.checks.map((c) => (
                      <span key={c.name} className={`badge ${c.ok ? "ok" : "bad"}`}>{c.ok ? "✓" : "✕"} {c.name}</span>
                    ))}
                  </div>
                  {m.status === "Open" && (
                    <div className="row">
                      <button className="btn btn-ok" onClick={() => mrAction("approve", m.id)}>Approve</button>
                      <button className="btn btn-primary" onClick={() => mrAction("merge", m.id)}>Merge</button>
                    </div>
                  )}
                </div>
              ))}
              {issues.map((i) => (
                <div key={i.id} style={{ fontSize: 12.5, padding: "6px 0", borderTop: "1px solid var(--line)" }}>
                  <b>{i.id}: {i.title}</b>
                  <div className="muted" style={{ fontSize: 11.5 }}>{i.body}</div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Automations inside Connected Tool */}
      {activeTool && (
        <div className="card" style={{ marginTop: 14, marginBottom: 0 }}>
          <div className="between" style={{ marginBottom: 8 }}>
            <div className="row" style={{ gap: 8 }}>
              <ToolAppIcon id={activeTool.tool_id} size={17} />
              <h4 style={{ margin: 0, fontSize: 14 }}>Automations connected to {activeTool.name}</h4>
            </div>
            <button
              type="button"
              className="btn"
              style={{ fontSize: 12 }}
              onClick={() => onCreateAppWorkflow(activeTool.tool_id)}
            >
              + Create {activeTool.name} workflow
            </button>
          </div>
          {workflows.filter((w) => w.nodes.some((n) => n.toolId === activeTool.tool_id)).length === 0 ? (
            <div className="muted" style={{ fontSize: 12.5 }}>
              No workflows use {activeTool.name} yet. Click &ldquo;+ Create {activeTool.name} workflow&rdquo; to build one with nodes.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {workflows
                .filter((w) => w.nodes.some((n) => n.toolId === activeTool.tool_id))
                .map((wf) => (
                  <div key={wf.workflow_id} className="between" style={{ padding: "8px 10px", borderRadius: 8, border: "1px solid var(--line)", background: "var(--bg-subtle)" }}>
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontWeight: 600, fontSize: 13 }}>{wf.name}</div>
                      <div className="muted" style={{ fontSize: 11.5 }}>
                        {wf.nodes.length} nodes · {wf.last_status || "Ready"}
                      </div>
                    </div>
                    <div className="row" style={{ flexShrink: 0 }}>
                      <button
                        type="button"
                        className={`badge ${wf.active ? "ok" : ""}`}
                        style={{ cursor: "pointer" }}
                        onClick={async () => {
                          await apiPost("/api/workflows/save", {
                            user: actor.user_id,
                            workflow_id: wf.workflow_id,
                            name: wf.name,
                            description: wf.description,
                            trigger_mode: wf.trigger_mode,
                            active: !wf.active,
                            nodes: wf.nodes,
                            edges: wf.edges,
                          });
                          onStateChanged();
                        }}
                      >
                        {wf.active ? "Active" : "Paused"}
                      </button>
                      <button
                        type="button"
                        className="btn"
                        style={{ fontSize: 11.5, padding: "4px 9px" }}
                        onClick={async () => {
                          const r = await apiPost<{ summary: string }>("/api/workflows/run", {
                            user: actor.user_id,
                            workflow_id: wf.workflow_id,
                          });
                          setActionMsg(r.summary);
                          onStateChanged();
                        }}
                      >
                        ▶ Run
                      </button>
                      <button
                        type="button"
                        className="btn btn-primary"
                        style={{ fontSize: 11.5, padding: "4px 9px" }}
                        onClick={() => onOpenWorkflow(wf.workflow_id)}
                      >
                        Edit nodes
                      </button>
                    </div>
                  </div>
                ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
