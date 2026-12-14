"use client";
import { useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";
import type {
  ApprovalDoc,
  ArtifactSpec,
  AskResponse,
  CalendarMeeting,
  ChatAttachment,
  ChatMessage,
  DocumentInspectResult,
  GitIssue,
  MergeRequest,
  MorningBrief,
  ProductTreeNode,
  RegisterRow,
  RoleUser,
  TeamsCard,
  TeamsMessage,
  ToolConnection,
  WaypointCR,
  WaypointInterface,
  WaypointRequirement,
} from "@/lib/types";
import {
  ArrowUpIcon,
  CheckIcon,
  CloseIcon,
  CopyIcon,
  EditIcon,
  PlusIcon,
  SplitColumnsIcon,
  ToolAppIcon,
} from "./AppIcons";
import { ArtifactInspectorPane } from "./ArtifactInspectorPane";
import { DocumentInspectorPane } from "./DocumentInspectorPane";

function userInitials(name: string): string {
  const words = name.replace(/[^A-Za-z0-9 ]+/g, " ").trim().split(/\s+/);
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  return name.slice(0, 2).toUpperCase() || "U";
}

function renderFormattedText(text: string) {
  const parts = text.split(/(\*\*[^*]+\*\*)/g);
  return parts.map((part, i) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4 ? (
      <strong key={i}>{part.slice(2, -2)}</strong>
    ) : (
      <span key={i}>{part}</span>
    )
  );
}

const TOOL_SCOPE_META: Record<string, { label: string; short: string; mention: string; hint: string }> = {
  all: { label: "All tools", short: "All", mention: "@All tools", hint: "Search across all connected apps" },
  m365: { label: "Microsoft 365", short: "M365", mention: "@Microsoft 365", hint: "Released docs, Word revisions & approvals" },
  teams: { label: "Microsoft Teams", short: "Teams", mention: "@Teams", hint: "Channel updates, @mentions & booked calls" },
  waypoint: { label: "WayPoint", short: "WayPoint", mention: "@WayPoint", hint: "Requirements, milestones & Change Requests" },
  gitlab: { label: "GitLab", short: "GitLab", mention: "@GitLab", hint: "Merge requests, CI checks & linked issues" },
};

function readFileAsBase64(file: File): Promise<{ data: string; previewUrl?: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const full = String(reader.result || "");
      const data = full.includes(",") ? full.split(",")[1] : "";
      const previewUrl = file.type.startsWith("image/") && file.size < 250_000 ? full : undefined;
      resolve({ data, previewUrl });
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

export function AskAndPlanConsole({
  actor,
  profileName,
  profileAvatar,
  messages,
  tools,
  briefing,
  waypointReqs = [],
  crs = [],
  productTree = [],
  waypointInterfaces = [],
  docs = [],
  registerRows = [],
  meetings = [],
  teamsCards = [],
  teamsMessages = [],
  mrs = [],
  issues = [],
  pendingPrompt,
  externalScope,
  onClearPendingPrompt,
  onClearExternalScope,
  onMessagesChange,
  onStateChanged,
  onDataModeChange,
  onToggleConnectTool,
  onOpenToolWorkspace,
}: {
  actor: RoleUser;
  profileName?: string;
  profileAvatar?: string | null;
  messages: ChatMessage[];
  tools: ToolConnection[];
  briefing?: MorningBrief | null;
  waypointReqs?: WaypointRequirement[];
  crs?: WaypointCR[];
  productTree?: ProductTreeNode[];
  waypointInterfaces?: WaypointInterface[];
  docs?: ApprovalDoc[];
  registerRows?: RegisterRow[];
  meetings?: CalendarMeeting[];
  teamsCards?: TeamsCard[];
  teamsMessages?: TeamsMessage[];
  mrs?: MergeRequest[];
  issues?: GitIssue[];
  pendingPrompt?: string | null;
  externalScope?: string | null;
  onClearPendingPrompt?: () => void;
  onClearExternalScope?: () => void;
  onMessagesChange: (nextMsgs: ChatMessage[], firstTitle?: string) => Promise<void>;
  onStateChanged: () => void;
  onDataModeChange: (modeLabel: string) => void;
  onToggleConnectTool: (toolId: string, nextConnected: boolean) => Promise<void>;
  onOpenToolWorkspace?: (toolId: string) => void;
}) {
  const [input, setInput] = useState("");
  const [selectedScope, setSelectedScope] = useState<string>("all");
  const [atMenuOpen, setAtMenuOpen] = useState(false);
  const [attachments, setAttachments] = useState<ChatAttachment[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selectedCite, setSelectedCite] = useState<string | null>(null);
  const [docData, setDocData] = useState<DocumentInspectResult | null>(null);
  const [docLoading, setDocLoading] = useState(false);
  const [activeArtifact, setActiveArtifact] = useState<ArtifactSpec | null>(null);
  const [splitToolId, setSplitToolId] = useState<string | null>(null);
  const [splitSecondToolId, setSplitSecondToolId] = useState<string | null>(null);
  const [draggingToolId, setDraggingToolId] = useState<string | null>(null);
  const [dropTargetZone, setDropTargetZone] = useState<"right" | "pane1" | "pane2" | null>(null);
  const [chatSplitPct, setChatSplitPct] = useState<number>(54);
  const [resizingSplit, setResizingSplit] = useState(false);
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);
  const [sentDrafts, setSentDrafts] = useState<Record<string, string>>({});
  const [editingIdx, setEditingIdx] = useState<number | null>(null);
  const [editingText, setEditingText] = useState("");
  const [teamMembers, setTeamMembers] = useState<{ user_id: string; handle: string; name: string; role: string }[]>([]);
  const [attachOpen, setAttachOpen] = useState(false);
  const [toolsPopoverOpen, setToolsPopoverOpen] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const splitLayoutRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const attachRef = useRef<HTMLDivElement | null>(null);
  const toolsRef = useRef<HTMLDivElement | null>(null);
  const atRef = useRef<HTMLDivElement | null>(null);
  const scrollBottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    try {
      const raw = localStorage.getItem(`cosmo-sent-drafts-${actor.user_id}`);
      setSentDrafts(raw ? (JSON.parse(raw) as Record<string, string>) : {});
    } catch {
      setSentDrafts({});
    }
    apiGet<{ user_id: string; handle: string; name: string; role: string }[]>("/api/team/directory", actor.user_id)
      .then((list) => setTeamMembers(list || []))
      .catch(() => setTeamMembers([]));
  }, [actor.user_id]);

  useEffect(() => {
    scrollBottomRef.current?.scrollIntoView({ behavior: "auto" });
  }, [messages.length, loading]);

  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [input]);

  useEffect(() => {
    function handleOutside(e: MouseEvent) {
      if (attachRef.current && !attachRef.current.contains(e.target as Node)) {
        setAttachOpen(false);
      }
      if (toolsRef.current && !toolsRef.current.contains(e.target as Node)) {
        setToolsPopoverOpen(false);
      }
      if (atRef.current && !atRef.current.contains(e.target as Node)) {
        setAtMenuOpen(false);
      }
    }
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, []);

  useEffect(() => {
    if (externalScope && TOOL_SCOPE_META[externalScope]) {
      setSelectedScope(externalScope);
      onClearExternalScope?.();
      inputRef.current?.focus();
    }
  }, [externalScope, onClearExternalScope]);

  useEffect(() => {
    if (pendingPrompt && pendingPrompt.trim()) {
      const q = pendingPrompt;
      onClearPendingPrompt?.();
      ask(q);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingPrompt]);

  useEffect(() => {
    if (!resizingSplit) return;
    function onMove(ev: MouseEvent) {
      const box = splitLayoutRef.current?.getBoundingClientRect();
      if (!box || box.width <= 0) return;
      const pct = ((ev.clientX - box.left) / box.width) * 100;
      setChatSplitPct(Math.max(36, Math.min(70, Math.round(pct))));
    }
    function onUp() {
      setResizingSplit(false);
    }
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [resizingSplit]);

  const coreTools = tools.filter((t) => t.builtin !== false);
  const connectedCount = coreTools.filter((t) => t.connected).length;

  function startToolDrag(e: React.DragEvent, toolId: string) {
    setDraggingToolId(toolId);
    e.dataTransfer.setData("text/cosmo-tool", toolId);
    e.dataTransfer.setData("text/plain", toolId);
    e.dataTransfer.effectAllowed = "copyMove";
  }

  function endToolDrag() {
    setDraggingToolId(null);
    setDropTargetZone(null);
  }

  function extractDroppedTool(e: React.DragEvent): string | null {
    const raw =
      e.dataTransfer.getData("text/cosmo-tool") ||
      e.dataTransfer.getData("text/plain") ||
      draggingToolId ||
      "";
    const cleaned = raw.trim();
    return ["all", "waypoint", "m365", "teams", "gitlab"].includes(cleaned) ? cleaned : null;
  }

  function handleWorkspaceDrop(e: React.DragEvent, target: "right" | "pane1" | "pane2") {
    e.preventDefault();
    e.stopPropagation();
    const dropped = extractDroppedTool(e);
    endToolDrag();
    if (!dropped) return;
    if (target === "pane2" && splitToolId) {
      setSplitSecondToolId(dropped === splitToolId ? null : dropped);
      return;
    }
    if (splitSecondToolId === dropped) {
      setSplitSecondToolId(null);
    }
    setSplitToolId(dropped);
  }

  function renderToolWorkspaceBody(toolId: string) {
    if (toolId === "all") {
      const pendingCrs = crs.filter((c) => c.status === "Pre-Staged" || c.status === "Pending");
      const openMrs = mrs.filter((m) => m.status === "Open" || m.status === "Pending");
      return (
        <>
          <div style={{ fontSize: 12.5, fontWeight: 700 }}>
            Company Split Workspace · {actor.role}
          </div>

          <div style={{ display: "grid", gap: 8 }}>
            {/* WayPoint summary */}
            <div style={{ padding: "9px 11px", borderRadius: 9, border: "1px solid var(--line)", background: "var(--bg-subtle)", display: "grid", gap: 5 }}>
              <div className="between" style={{ gap: 8 }}>
                <span className="row" style={{ gap: 6, fontWeight: 700, fontSize: 12.5 }}>
                  <ToolAppIcon id="waypoint" size={14} />
                  <span>WayPoint</span>
                </span>
                <button type="button" className="filter-pill" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => setSplitToolId("waypoint")}>
                  {waypointReqs.length} reqs · {pendingCrs.length} pending CRN
                </button>
              </div>
              {crs.slice(0, 2).map((cr) => (
                <div key={cr.cr_id} className="between" style={{ fontSize: 12, gap: 6 }}>
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    <b className="mono">{cr.crn_label || cr.cr_id}</b> · {cr.req_id} — {cr.reason || cr.diff.delta_summary}
                  </span>
                  <span className={`badge ${cr.status === "Committed" || cr.status === "Submitted" ? "ok" : "warn"}`} style={{ fontSize: 10 }}>
                    {cr.status}
                  </span>
                </div>
              ))}
            </div>

            {/* Microsoft 365 summary */}
            <div style={{ padding: "9px 11px", borderRadius: 9, border: "1px solid var(--line)", background: "var(--bg-subtle)", display: "grid", gap: 5 }}>
              <div className="between" style={{ gap: 8 }}>
                <span className="row" style={{ gap: 6, fontWeight: 700, fontSize: 12.5 }}>
                  <ToolAppIcon id="m365" size={14} />
                  <span>Microsoft 365 (SharePoint)</span>
                </span>
                <button type="button" className="filter-pill" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => setSplitToolId("m365")}>
                  {registerRows.length} docs · {docs.length} approvals
                </button>
              </div>
              {registerRows.slice(0, 3).map((r) => (
                <div key={`${r.doc_id}-${r.revision}`} className="between" style={{ fontSize: 12, gap: 6 }}>
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    <b className="mono">{r.doc_id}</b> Rev {r.revision} · {r.title}
                  </span>
                  <span className="badge ok" style={{ fontSize: 10 }}>{r.released_by || r.status}</span>
                </div>
              ))}
            </div>

            {/* Microsoft Teams summary */}
            <div style={{ padding: "9px 11px", borderRadius: 9, border: "1px solid var(--line)", background: "var(--bg-subtle)", display: "grid", gap: 5 }}>
              <div className="between" style={{ gap: 8 }}>
                <span className="row" style={{ gap: 6, fontWeight: 700, fontSize: 12.5 }}>
                  <ToolAppIcon id="teams" size={14} />
                  <span>Microsoft Teams</span>
                </span>
                <button type="button" className="filter-pill" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => setSplitToolId("teams")}>
                  {teamsMessages.length} chats · {meetings.length} calls
                </button>
              </div>
              {teamsMessages.slice(0, 2).map((m) => (
                <div key={m.msg_id} style={{ fontSize: 12 }}>
                  <b>{m.channel}</b> <span className="muted">{m.sender_handle}:</span> {m.text}
                </div>
              ))}
            </div>

            {/* GitLab summary */}
            <div style={{ padding: "9px 11px", borderRadius: 9, border: "1px solid var(--line)", background: "var(--bg-subtle)", display: "grid", gap: 5 }}>
              <div className="between" style={{ gap: 8 }}>
                <span className="row" style={{ gap: 6, fontWeight: 700, fontSize: 12.5 }}>
                  <ToolAppIcon id="gitlab" size={14} />
                  <span>GitLab</span>
                </span>
                <button type="button" className="filter-pill" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => setSplitToolId("gitlab")}>
                  {openMrs.length} open MR · {issues.length} issue
                </button>
              </div>
              {mrs.slice(0, 2).map((m) => (
                <div key={m.id} className="between" style={{ fontSize: 12, gap: 6 }}>
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    <b className="mono">{m.id}</b> · {m.title}
                  </span>
                  <span className={`badge ${m.status === "Merged" ? "ok" : "warn"}`} style={{ fontSize: 10 }}>{m.status}</span>
                </div>
              ))}
            </div>
          </div>
        </>
      );
    }
    if (toolId === "waypoint") {
      return (
        <>
          <div style={{ fontSize: 12.5, fontWeight: 700 }}>
            Requirements &amp; CRNs ({waypointReqs.length} reqs · {crs.length} CRNs · {productTree.length} nodes · {waypointInterfaces.length} ICDs)
          </div>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Req</th>
                  <th>Node</th>
                  <th>Shall Statement</th>
                  <th>Comp.</th>
                </tr>
              </thead>
              <tbody>
                {waypointReqs.map((r) => (
                  <tr key={r.req_id}>
                    <td className="mono"><b>{r.req_id}</b></td>
                    <td className="mono">{r.product_id || r.subsystem}</td>
                    <td style={{ fontSize: 11.5 }}>{r.shall_statement || r.title}</td>
                    <td><span className={`badge ${r.compliance_status === "NC" ? "warn" : "ok"}`}>{r.compliance_status || "C"}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>CRN</th>
                  <th>Type</th>
                  <th>Req</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {crs.map((cr) => (
                  <tr key={cr.cr_id}>
                    <td className="mono"><b>{cr.crn_label || cr.cr_id}</b></td>
                    <td>{(cr.change_type || "deviation").toUpperCase()}</td>
                    <td className="mono">{cr.req_id}</td>
                    <td><span className={`badge ${cr.status === "Committed" || cr.status === "Submitted" ? "ok" : "warn"}`}>{cr.status}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      );
    }
    if (toolId === "m365") {
      return (
        <>
          <div style={{ fontSize: 12.5, fontWeight: 700 }}>
            Released &amp; Pending Docs ({registerRows.length + docs.length})
          </div>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Document</th>
                  <th>Rev</th>
                  <th>Owner / Released By</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {docs.map((d) => (
                  <tr key={d.id}>
                    <td><b>{d.doc_id}</b> · {d.title}</td>
                    <td className="mono">{d.revision}</td>
                    <td style={{ fontSize: 11.5 }}>{d.submitted_by}</td>
                    <td><span className="badge warn">{d.status}</span></td>
                  </tr>
                ))}
                {registerRows.map((r) => (
                  <tr key={`${r.doc_id}-${r.revision}`}>
                    <td><b>{r.doc_id}</b> · {r.title}</td>
                    <td className="mono">{r.revision}</td>
                    <td style={{ fontSize: 11.5 }}>{r.released_by || "Engineering Lead"}</td>
                    <td><span className="badge ok">{r.status}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      );
    }
    if (toolId === "teams") {
      return (
        <>
          <div style={{ fontSize: 12.5, fontWeight: 700 }}>
            Channel Chats ({teamsMessages.length}) · Calls ({meetings.length}) · Cards ({teamsCards.length})
          </div>
          <div style={{ display: "grid", gap: 6 }}>
            {teamsMessages.map((m) => (
              <div key={m.msg_id} style={{ padding: "7px 9px", borderRadius: 8, border: "1px solid var(--line)", background: "var(--bg-subtle)" }}>
                <div className="between" style={{ gap: 6 }}>
                  <span style={{ fontSize: 11.5, fontWeight: 700 }}>{m.channel} · {m.sender_handle}</span>
                  <span className="muted mono" style={{ fontSize: 10.5 }}>{m.timestamp}</span>
                </div>
                <div style={{ fontSize: 12, marginTop: 3 }}>{m.text}</div>
              </div>
            ))}
          </div>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Time / Target</th>
                  <th>Title</th>
                  <th>Organizer / Status</th>
                </tr>
              </thead>
              <tbody>
                {meetings.map((m) => (
                  <tr key={m.meeting_id}>
                    <td className="mono">{m.time}</td>
                    <td><b>{m.title}</b></td>
                    <td>{m.organizer}</td>
                  </tr>
                ))}
                {teamsCards.map((c) => (
                  <tr key={c.card_id}>
                    <td className="mono">{c.target_role}</td>
                    <td><b>{c.title}</b></td>
                    <td><span className="badge">{c.status}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      );
    }
    return (
      <>
        <div style={{ fontSize: 12.5, fontWeight: 700 }}>
          Merge Requests &amp; Issues ({mrs.length} MRs · {issues.length} issues)
        </div>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>ID</th>
                <th>Title</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {mrs.map((m) => (
                <tr key={m.id}>
                  <td className="mono"><b>{m.id}</b></td>
                  <td>{m.title}</td>
                  <td><span className={`badge ${m.status === "Merged" ? "ok" : "warn"}`}>{m.status}</span></td>
                </tr>
              ))}
              {issues.map((iss) => (
                <tr key={iss.id}>
                  <td className="mono"><b>{iss.id}</b></td>
                  <td>{iss.title}</td>
                  <td><span className="badge ok">Synced</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </>
    );
  }

  function handleInputChange(val: string) {
    setInput(val);
    if (/(?:^|\s)@$/.test(val) || /^@[a-z0-9 ]{0,14}$/i.test(val.trim())) {
      setAtMenuOpen(true);
      setToolsPopoverOpen(false);
      setAttachOpen(false);
    } else if (!val.includes("@")) {
      setAtMenuOpen(false);
    }
  }

  function applyMentionScope(scopeId: string) {
    setSelectedScope(scopeId);
    setAtMenuOpen(false);
    setToolsPopoverOpen(false);
    // Strip trailing partial @query token from input
    setInput((prev) => prev.replace(/(?:^|\s)@[a-z0-9 ]*$/i, "").trimStart());
    inputRef.current?.focus();
  }

  function applyMentionMember(handle: string) {
    setAtMenuOpen(false);
    setToolsPopoverOpen(false);
    setInput((prev) => {
      const cleaned = prev.replace(/(?:^|\s)@[a-z0-9 ]*$/i, "");
      return `${cleaned}${cleaned && !cleaned.endsWith(" ") ? " " : ""}${handle} `;
    });
    inputRef.current?.focus();
  }

  async function saveEditedMessage(idx: number) {
    const clean = editingText.trim();
    if (!clean || loading) return;
    const orig = messages[idx];
    const prior = messages.slice(0, idx);
    const activeScope = orig?.tool_scope || selectedScope || "all";
    const foundMentions = (clean.match(/@[a-z0-9_]+/gi) || []).filter((m) =>
      teamMembers.some((tm) => tm.handle.toLowerCase() === m.toLowerCase())
    );
    const editedMsg: ChatMessage = {
      ...orig,
      who: "me",
      text: clean,
      mentions: foundMentions.length > 0 ? foundMentions : undefined,
    };
    const nextHistory = [...prior, editedMsg];
    setEditingIdx(null);
    setEditingText("");
    setError("");
    setLoading(true);
    try {
      await onMessagesChange(nextHistory);
      const res = await apiPost<AskResponse>("/api/chat", {
        user: actor.user_id,
        message: clean,
        tool_scope: activeScope,
        use_llm: true,
        attachments: [],
      });
      if (res.data_mode) {
        onDataModeChange(res.data_mode);
      }
      await onMessagesChange([...nextHistory, { who: "bot", res }]);
      onStateChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to re-send edited message");
    } finally {
      setLoading(false);
    }
  }

  async function inspectCitation(cite: string) {
    setSelectedCite(cite);
    setDocLoading(true);
    try {
      const res = await apiGet<DocumentInspectResult>(
        `/api/document/inspect?cite=${encodeURIComponent(cite)}`,
        actor.user_id
      );
      setDocData(res);
    } catch (e) {
      setDocData({
        allowed: false,
        resource: cite,
        reason: e instanceof Error ? e.message : "You don't have access to this document. Ask the owner.",
        fallback_owner: "CEO / Leadership (@ceo) or Systems / AI Engineer (@ai)",
      });
    } finally {
      setDocLoading(false);
    }
  }

  async function handleFilesPicked(files: FileList | null) {
    if (!files) return;
    const next: ChatAttachment[] = [];
    for (const file of Array.from(files).slice(0, 4)) {
      const { data, previewUrl } = await readFileAsBase64(file);
      next.push({
        name: file.name,
        mime: file.type || "application/octet-stream",
        size: file.size,
        data,
        previewUrl,
      });
    }
    setAttachments((prev) => [...prev, ...next].slice(0, 4));
  }

  async function ask(qText?: string) {
    const rawMsg = (qText ?? input).trim();
    const activeAtts = qText ? [] : attachments;
    if ((!rawMsg && activeAtts.length === 0) || loading) return;

    const displayPrompt =
      rawMsg || `Analyze attached file${activeAtts.length > 1 ? "s" : ""}: ${activeAtts.map((a) => a.name).join(", ")}`;

    if (!qText) {
      setInput("");
      setAttachments([]);
    }
    setAttachOpen(false);
    setToolsPopoverOpen(false);
    setAtMenuOpen(false);
    setError("");
    setLoading(true);

    const foundMentions = (displayPrompt.match(/@[a-z0-9_]+/gi) || []).filter((m) =>
      teamMembers.some((tm) => tm.handle.toLowerCase() === m.toLowerCase())
    );
    const activeScope = qText ? selectedScope : selectedScope;
    const persistedAtts = activeAtts.map((a) => ({ name: a.name, mime: a.mime, size: a.size, previewUrl: a.previewUrl }));
    const withUser: ChatMessage[] = [
      ...messages,
      {
        who: "me",
        text: displayPrompt,
        mentions: foundMentions.length > 0 ? foundMentions : undefined,
        tool_scope: activeScope !== "all" ? activeScope : undefined,
        attachments: persistedAtts,
      },
    ];
    try {
      await onMessagesChange(withUser, displayPrompt.slice(0, 48));
      const res = await apiPost<AskResponse>("/api/chat", {
        user: actor.user_id,
        message: displayPrompt,
        tool_scope: activeScope,
        use_llm: true,
        attachments: activeAtts.map((a) => ({ name: a.name, mime: a.mime, size: a.size, data: a.data })),
      });
      if (res.data_mode) {
        onDataModeChange(res.data_mode);
      }
      const nextMsgs: ChatMessage[] = [...withUser, { who: "bot", res }];
      await onMessagesChange(nextMsgs);
      onStateChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Request failed");
    } finally {
      setLoading(false);
    }
  }

  async function handleSendForApproval(draftId: string, title: string, target: string, summary: string) {
    try {
      const res = await apiPost<{ ok: boolean; status: string }>("/api/draft/send_for_approval", {
        user: actor.user_id,
        draft_id: draftId,
        title,
        target,
        summary,
      });
      setSentDrafts((prev) => {
        const next = { ...prev, [draftId]: res.status };
        try {
          localStorage.setItem(`cosmo-sent-drafts-${actor.user_id}`, JSON.stringify(next));
        } catch {
          // Ignore storage errors
        }
        return next;
      });
      onStateChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to send for approval");
    }
  }

  async function copyAnswer(idx: number, text: string) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const el = document.createElement("textarea");
      el.value = text;
      document.body.appendChild(el);
      el.select();
      document.execCommand("copy");
      document.body.removeChild(el);
    }
    setCopiedIdx(idx);
    setTimeout(() => {
      setCopiedIdx((cur) => (cur === idx ? null : cur));
    }, 1500);
  }

  const scopeMeta = TOOL_SCOPE_META[selectedScope] || TOOL_SCOPE_META.all;
  const signedDisplayName = profileName?.trim() || actor.name || actor.role;

  return (
    <div
      ref={splitLayoutRef}
      className={`claude-split-layout ${splitToolId ? "has-split" : ""}`}
      onDragOver={(e) => {
        if (!splitToolId && draggingToolId) {
          e.preventDefault();
          setDropTargetZone("right");
        }
      }}
      onDrop={(e) => {
        if (!splitToolId) {
          handleWorkspaceDrop(e, "right");
        }
      }}
    >
      <div
        className="claude-chat-col"
        style={splitToolId ? { flex: `0 0 ${chatSplitPct}%`, width: `${chatSplitPct}%` } : undefined}
      >
        <div className="claude-scroll">
          <div className="claude-inner">
          {messages.length === 0 && (
            <div className="claude-empty">
              <h2 style={{ margin: "0 0 6px", fontSize: 22, fontWeight: 700, letterSpacing: "-0.02em" }}>
                Cosmo Assistant
              </h2>
              <p className="muted" style={{ margin: "0 0 16px", fontSize: 13 }}>
                Ask a question across Microsoft 365, Teams, WayPoint, and GitLab — or view a daily brief.
              </p>

              <div className="quick-prompt-grid">
                <button
                  type="button"
                  className="quick-prompt-chip"
                  onClick={() => ask("Summarize today's brief and pending approvals")}
                >
                  Today&apos;s brief &amp; key findings
                </button>
              </div>
            </div>
          )}

          {messages.map((entry, idx) => {
            if (entry.who === "me") {
              const otherSender =
                entry.sender_name && entry.sender_name !== signedDisplayName ? entry.sender_name : null;
              const isEditing = editingIdx === idx;
              return (
                <div key={idx} className={`msg-turn-user ${otherSender ? "has-other-sender" : "claude-self"}`}>
                  {otherSender && (
                    <div className="turn-header">
                      <span className="turn-avatar-user" aria-hidden="true">
                        {userInitials(otherSender)}
                      </span>
                      <span className="turn-name">{otherSender}</span>
                    </div>
                  )}

                  {(entry.tool_scope && TOOL_SCOPE_META[entry.tool_scope]) || (entry.mentions && entry.mentions.length > 0) ? (
                    <div className="row" style={{ gap: 5, flexWrap: "wrap", marginBottom: 4 }}>
                      {entry.tool_scope && TOOL_SCOPE_META[entry.tool_scope] && (
                        <span className="badge" style={{ fontSize: 10.5, padding: "1px 6px", gap: 4 }}>
                          <ToolAppIcon id={entry.tool_scope} size={11} />
                          <span>{TOOL_SCOPE_META[entry.tool_scope].mention}</span>
                        </span>
                      )}
                      {(entry.mentions || []).map((m) => (
                        <span key={m} className="badge ok" style={{ fontSize: 10.5, padding: "1px 6px" }}>
                          {m}
                        </span>
                      ))}
                    </div>
                  ) : null}

                  {entry.attachments && entry.attachments.length > 0 && (
                    <div className="row" style={{ marginBottom: 6 }}>
                      {entry.attachments.map((att, ai) =>
                        att.previewUrl ? (
                          <img
                            key={ai}
                            src={att.previewUrl}
                            alt={att.name}
                            style={{ maxWidth: 160, maxHeight: 110, borderRadius: 8, border: "1px solid var(--line)" }}
                          />
                        ) : (
                          <span key={ai} className="badge">
                            {att.name}
                          </span>
                        )
                      )}
                    </div>
                  )}

                  {isEditing ? (
                    <div style={{ display: "grid", gap: 8 }}>
                      <textarea
                        className="input"
                        rows={2}
                        style={{ minHeight: 54, resize: "vertical", padding: "6px 8px", width: "100%" }}
                        value={editingText}
                        autoFocus
                        onChange={(e) => setEditingText(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !e.shiftKey) {
                            e.preventDefault();
                            saveEditedMessage(idx);
                          } else if (e.key === "Escape") {
                            setEditingIdx(null);
                            setEditingText("");
                          }
                        }}
                      />
                      <div className="row" style={{ gap: 6, justifyContent: "flex-end" }}>
                        <button
                          type="button"
                          className="btn"
                          style={{ height: 28, fontSize: 12 }}
                          onClick={() => {
                            setEditingIdx(null);
                            setEditingText("");
                          }}
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          className="btn btn-primary"
                          style={{ height: 28, fontSize: 12 }}
                          disabled={!editingText.trim() || loading}
                          onClick={() => saveEditedMessage(idx)}
                        >
                          Save &amp; Send
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="between" style={{ alignItems: "flex-start", gap: 8 }}>
                      <div className="turn-body-text" style={{ paddingLeft: 0 }}>
                        {entry.text}
                      </div>
                      {!otherSender && (
                        <button
                          type="button"
                          className="user-msg-edit-btn"
                          aria-label="Edit message"
                          title="Edit message"
                          onClick={() => {
                            setEditingIdx(idx);
                            setEditingText(entry.text || "");
                          }}
                        >
                          <EditIcon size={12} />
                        </button>
                      )}
                    </div>
                  )}
                </div>
              );
            }
            return (
              <div key={idx} className="msg-turn-assistant">
                <div className="turn-header">
                  <ToolAppIcon id="ai" size={22} />
                  <span className="turn-name">Cosmo Assistant</span>
                </div>
                <div className="turn-assistant-body">
                  {entry.res && (
                    <>
                    {/* Live Tool Execution Trace inside chat */}
                    {entry.res.tool_steps && entry.res.tool_steps.length > 0 && (
                      <details className="claude-trace" open>
                        <summary className="muted" style={{ cursor: "pointer", fontSize: 12, fontWeight: 600 }}>
                          Ran {entry.res.tool_steps.length} check{entry.res.tool_steps.length === 1 ? "" : "s"} · {entry.res.recall_ms} ms
                          {entry.res.zero_llm_replay ? " · Verified" : ""}
                        </summary>
                        <div style={{ marginTop: 6 }}>
                          {entry.res.tool_steps.map((st) => (
                            <div key={st.id} className="claude-step">
                              <div>
                                <span
                                  className={`badge ${
                                    st.status === "deny"
                                      ? "bad"
                                      : st.status === "warn"
                                      ? "warn"
                                      : st.status === "replay"
                                      ? "ok"
                                      : ""
                                  }`}
                                  style={{ marginRight: 6 }}
                                >
                                  {st.tool}
                                </span>
                                <span>{st.label}</span>
                              </div>
                              <div className="row" style={{ flexShrink: 0 }}>
                                {st.source_ref && (
                                  <button
                                    type="button"
                                    className="cite-chip"
                                    style={{ padding: "2px 6px", fontSize: 11 }}
                                    onClick={() => inspectCitation(st.source_ref!)}
                                  >
                                    View source
                                  </button>
                                )}
                                <span className="mono muted" style={{ fontSize: 11 }}>
                                  {st.duration_ms}ms
                                </span>
                              </div>
                            </div>
                          ))}
                        </div>
                      </details>
                    )}

                    {/* Special State: Access restricted */}
                    {entry.res.special_state === "access_restricted" && (
                      <div className="card card-bad" style={{ marginBottom: 8 }}>
                        <div className="badge bad" style={{ marginBottom: 6 }}>Access restricted</div>
                        <div style={{ fontSize: 14, fontWeight: 600 }}>
                          You don&apos;t have access to this document. Ask the owner.
                        </div>
                        {entry.res.fallback_owner && (
                          <div className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>
                            Owner: {entry.res.fallback_owner}
                          </div>
                        )}
                      </div>
                    )}

                    {/* Special State: I don't know */}
                    {entry.res.special_state === "dont_know" && (
                      <div className="card" style={{ marginBottom: 8 }}>
                        <div className="badge warn" style={{ marginBottom: 6 }}>I don&apos;t know</div>
                        <div style={{ fontSize: 14, lineHeight: 1.55 }}>{entry.res.answer}</div>
                        {entry.res.topic_owner && (
                          <div className="muted" style={{ fontSize: 12.5, marginTop: 6 }}>
                            Suggested owner: <b>{entry.res.topic_owner}</b>
                          </div>
                        )}
                      </div>
                    )}

                    {/* Structured AI Answer */}
                    {entry.res.special_state !== "access_restricted" && entry.res.special_state !== "dont_know" && (
                      <div style={{ whiteSpace: "pre-wrap", fontSize: 14, lineHeight: 1.65 }}>
                        {renderFormattedText(entry.res.answer)}
                      </div>
                    )}

                    {/* Special State: Draft action -> Send for approval in Power Automate (never Apply / Release) */}
                    {entry.res.draft && (
                      <div className="draft-action-card">
                        <div className="between" style={{ marginBottom: 6 }}>
                          <b style={{ fontSize: 13.5 }}>{entry.res.draft.title}</b>
                          <span className={`badge ${sentDrafts[entry.res.draft.draft_id] ? "ok" : "warn"}`}>
                            {sentDrafts[entry.res.draft.draft_id] || entry.res.draft.status}
                          </span>
                        </div>
                        <div className="muted" style={{ fontSize: 12.5, marginBottom: 8 }}>
                          Target: <span className="mono">{entry.res.draft.target}</span> · {entry.res.draft.summary}
                        </div>
                        <div className="between">
                          <span className="muted" style={{ fontSize: 11.5 }}>
                            Approvals run in {entry.res.draft.approval_channel}
                          </span>
                          <button
                            type="button"
                            className="btn btn-primary"
                            style={{ fontSize: 12 }}
                            disabled={Boolean(sentDrafts[entry.res.draft.draft_id])}
                            onClick={() =>
                              handleSendForApproval(
                                entry.res!.draft!.draft_id,
                                entry.res!.draft!.title,
                                entry.res!.draft!.target,
                                entry.res!.draft!.summary
                              )
                            }
                          >
                            {sentDrafts[entry.res.draft.draft_id] ? "Sent for approval" : "Send for approval"}
                          </button>
                        </div>
                      </div>
                    )}

                    {/* Composable Artifact Preview Card (ChatGSFC / LibreChat style) */}
                    {entry.res.artifact && (
                      <div className="artifact-launch-card">
                        <div style={{ minWidth: 0 }}>
                          <div style={{ fontWeight: 700, fontSize: 13 }}>{entry.res.artifact.title}</div>
                          <div className="muted" style={{ fontSize: 11.5 }}>{entry.res.artifact.subtitle}</div>
                        </div>
                        <button
                          type="button"
                          className="btn"
                          style={{ fontSize: 12, flexShrink: 0 }}
                          onClick={() => setActiveArtifact(entry.res!.artifact!)}
                        >
                          Preview matrix
                        </button>
                      </div>
                    )}

                    {/* Enriched Sources chips with Connected Tool icon + Owner / Approver / Changed-by */}
                    {entry.res.sources && entry.res.sources.length > 0 && (
                      <div style={{ marginTop: 10 }}>
                        <div className="sources-bar" style={{ marginTop: 0 }}>
                          <span className="sources-label">Sources:</span>
                          {entry.res.sources.map((src) => {
                            const card = entry.res?.source_cards?.find((c) => c.cite === src);
                            const whoTag = card?.approved_by || card?.changed_by || card?.owner || "";
                            return (
                              <button
                                key={src}
                                type="button"
                                draggable={Boolean(card?.tool_id)}
                                onDragStart={(e) => card?.tool_id && startToolDrag(e, card.tool_id)}
                                onDragEnd={endToolDrag}
                                className={`cite-chip ${selectedCite === src ? "active" : ""}`}
                                onClick={() => inspectCitation(src)}
                                title={
                                  card?.tool_id
                                    ? `${whoTag ? `${card.tool_name} · ${whoTag}` : src} · Drag to split workspace`
                                    : whoTag || src
                                }
                              >
                                {card?.tool_id && <ToolAppIcon id={card.tool_id} size={12} />}
                                <span>{src}</span>
                                {whoTag && (
                                  <span className="muted" style={{ fontSize: 10.5 }}>
                                    · {whoTag}
                                  </span>
                                )}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {/* Answer Actions: Copy + Parallel Split Multi-View */}
                    <div className="feedback-row">
                      <button
                        type="button"
                        className={`feedback-btn ${copiedIdx === idx ? "active-up" : ""}`}
                        aria-label="Copy answer"
                        title={copiedIdx === idx ? "Copied" : "Copy answer"}
                        onClick={() => copyAnswer(idx, entry.res?.answer || "")}
                      >
                        {copiedIdx === idx ? <CheckIcon size={13} /> : <CopyIcon size={13} />}
                        <span>{copiedIdx === idx ? "Copied" : "Copy"}</span>
                      </button>
                      <button
                        type="button"
                        className={`feedback-btn ${splitToolId ? "active-up" : ""}`}
                        title="Open side-by-side Split view beside this answer"
                        onClick={() => {
                          const inferredTool =
                            entry.res?.source_cards?.[0]?.tool_id ||
                            (selectedScope !== "all" ? selectedScope : "all");
                          if (splitToolId) {
                            setSplitToolId(null);
                            setSplitSecondToolId(null);
                          } else {
                            setSplitToolId(inferredTool);
                          }
                        }}
                      >
                        <SplitColumnsIcon size={12} />
                        <span>{splitToolId ? "Close split" : "Split view"}</span>
                      </button>
                    </div>
                  </>
                  )}
                </div>
              </div>
            );
          })}

          {loading && (
            <div className="msg-assistant muted" style={{ fontSize: 13 }}>
              Checking authorized sources...
            </div>
          )}

          {error && (
            <div className="badge bad" style={{ padding: "8px 10px", marginBottom: 10 }}>
              {error}
            </div>
          )}

          <div ref={scrollBottomRef} />
        </div>
      </div>

      {/* Bottom Chat Composer (+ Attach, @Tool Mention/Connect tools, and Send) */}
      <div className="claude-composer-dock">
        <div className="claude-composer-box" style={{ position: "relative" }}>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept="image/*,.pdf,.docx,.doc,.xlsx,.xls,.step,.stp,.csv,.txt,.json,.yaml,.yml,.md"
            style={{ display: "none" }}
            onChange={(e) => {
              handleFilesPicked(e.target.files);
              e.target.value = "";
            }}
          />

          {/* Inline @Mention Popover when typing '@' in chat */}
          {atMenuOpen && (
            <div ref={atRef} className="composer-popover" style={{ left: 10, bottom: "calc(100% + 6px)", width: 280 }}>
              <div className="muted" style={{ fontSize: 11, fontWeight: 600, padding: "4px 8px" }}>
                MENTION TOOL FOR DIRECT ANSWER
              </div>
              <button type="button" className="tool-pop-row" style={{ width: "100%", border: 0, background: selectedScope === "all" ? "var(--surface-soft)" : "transparent", cursor: "pointer" }} onClick={() => applyMentionScope("all")}>
                <div style={{ textAlign: "left" }}>
                  <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink)" }}>@All connected tools</div>
                  <div className="muted" style={{ fontSize: 11 }}>Search all synced tools &amp; specs</div>
                </div>
              </button>
              {coreTools.map((t) => (
                <button
                  key={t.tool_id}
                  type="button"
                  className="tool-pop-row"
                  style={{
                    width: "100%",
                    border: 0,
                    background: selectedScope === t.tool_id ? "var(--surface-soft)" : "transparent",
                    cursor: "pointer",
                  }}
                  onClick={() => applyMentionScope(t.tool_id)}
                >
                  <span className="row" style={{ gap: 8 }}>
                    <ToolAppIcon id={t.tool_id} size={15} />
                    <div style={{ textAlign: "left" }}>
                      <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink)" }}>
                        {TOOL_SCOPE_META[t.tool_id]?.mention || `@${t.name}`}
                      </div>
                      <div className="muted" style={{ fontSize: 10.5 }}>
                        {TOOL_SCOPE_META[t.tool_id]?.hint || t.subtitle}
                      </div>
                    </div>
                  </span>
                </button>
              ))}
              {teamMembers.filter((tm) => tm.user_id !== actor.user_id).length > 0 && (
                <>
                  <div className="muted" style={{ fontSize: 10.5, fontWeight: 600, padding: "6px 8px 3px", borderTop: "1px solid var(--line)", marginTop: 4 }}>
                    MENTION TEAM MEMBER
                  </div>
                  <div style={{ maxHeight: 140, overflowY: "auto", overflowX: "hidden" }}>
                    {teamMembers
                      .filter((tm) => tm.user_id !== actor.user_id)
                      .map((tm) => (
                        <button
                          key={tm.user_id}
                          type="button"
                          className="tool-pop-row"
                          style={{ width: "100%", border: 0, background: "transparent", cursor: "pointer" }}
                          onClick={() => applyMentionMember(tm.handle)}
                        >
                          <span className="row" style={{ gap: 8 }}>
                            <span className="turn-avatar-user" style={{ width: 20, height: 20, fontSize: 9.5 }}>
                              {userInitials(tm.name)}
                            </span>
                            <div style={{ textAlign: "left", minWidth: 0 }}>
                              <div style={{ fontSize: 12, fontWeight: 600, color: "var(--ink)" }}>{tm.name}</div>
                              <div className="muted" style={{ fontSize: 10.5 }}>{tm.handle}</div>
                            </div>
                          </span>
                        </button>
                      ))}
                  </div>
                </>
              )}
            </div>
          )}

          {selectedScope !== "all" && (
            <div className="row" style={{ marginBottom: 6 }}>
              <span className="att-chip" style={{ gap: 6 }}>
                <ToolAppIcon id={selectedScope} size={13} />
                <span style={{ fontWeight: 600 }}>{scopeMeta.mention}</span>
                <span className="muted" style={{ fontSize: 11 }}>Direct answer mode</span>
                <button
                  type="button"
                  className="icon-btn"
                  style={{ width: 18, height: 18 }}
                  aria-label="Clear tool filter"
                  onClick={() => setSelectedScope("all")}
                >
                  <CloseIcon size={11} />
                </button>
              </span>
            </div>
          )}

          {attachments.length > 0 && (
            <div className="composer-attachments">
              {attachments.map((att, i) => (
                <div key={`${att.name}-${i}`} className="att-chip">
                  {att.previewUrl ? (
                    <img src={att.previewUrl} alt={att.name} className="att-thumb" />
                  ) : (
                    <span className="mono" style={{ fontSize: 11, fontWeight: 700 }}>FILE</span>
                  )}
                  <span style={{ maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {att.name}
                  </span>
                  <button
                    type="button"
                    className="icon-btn"
                    style={{ width: 20, height: 20 }}
                    onClick={() => setAttachments((prev) => prev.filter((_, idx) => idx !== i))}
                    aria-label="Remove attachment"
                  >
                    <CloseIcon size={12} />
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="claude-input-row">
            <textarea
              ref={inputRef}
              rows={1}
              className="claude-input"
              placeholder={
                selectedScope === "all"
                  ? `Ask Cosmo Assistant or paste multi-line text (${actor.role})...`
                  : `Ask directly inside ${scopeMeta.label} or paste text...`
              }
              value={input}
              onChange={(e) => handleInputChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape" && atMenuOpen) {
                  setAtMenuOpen(false);
                } else if (e.key === "Enter" && !e.shiftKey && !atMenuOpen) {
                  e.preventDefault();
                  ask();
                }
              }}
            />
          </div>

          <div className="composer-toolbar">
            <div className="composer-left-tools">
              {/* + Upload files & images directly */}
              <button
                type="button"
                className="composer-tool-btn"
                onClick={() => {
                  setAttachOpen(false);
                  setToolsPopoverOpen(false);
                  setAtMenuOpen(false);
                  fileInputRef.current?.click();
                }}
                aria-label="Upload files or images"
                title="Upload files or images"
              >
                <PlusIcon size={15} />
              </button>

              {/* Single Connected Tool Filter Pill (All tools by default, or select 1 tool) */}
              <div ref={toolsRef} style={{ position: "relative" }}>
                <button
                  type="button"
                  className="composer-tools-pill"
                  onClick={() => {
                    setToolsPopoverOpen(!toolsPopoverOpen);
                    setAttachOpen(false);
                    setAtMenuOpen(false);
                  }}
                  title="Answer across all tools or scope to one connected tool"
                >
                  <span className="tool-mini-stack">
                    {selectedScope === "all" ? (
                      coreTools.slice(0, 4).map((t) => (
                        <span key={t.tool_id} style={{ opacity: t.connected ? 1 : 0.4 }}>
                          <ToolAppIcon id={t.tool_id} size={13} />
                        </span>
                      ))
                    ) : (
                      <ToolAppIcon id={selectedScope} size={13} />
                    )}
                  </span>
                  <span>
                    {selectedScope === "all" ? `All tools (${connectedCount})` : scopeMeta.mention}
                  </span>
                </button>
                {toolsPopoverOpen && (
                  <div className="composer-popover" style={{ width: 264 }}>
                    <div className="muted" style={{ fontSize: 11, fontWeight: 600, padding: "4px 8px" }}>
                      SCOPE CHAT TO CONNECTED TOOL
                    </div>
                    <div className="tool-pop-row">
                      <button
                        type="button"
                        className="tool-pop-open"
                        onClick={() => applyMentionScope("all")}
                      >
                        <div style={{ textAlign: "left" }}>
                          <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink)" }}>All connected tools</div>
                          <div className="muted" style={{ fontSize: 10.5 }}>
                            Search SharePoint, WayPoint, Teams &amp; GitLab
                          </div>
                        </div>
                      </button>
                      {selectedScope === "all" && <span className="badge ok" style={{ fontSize: 10 }}>Active</span>}
                    </div>
                    {coreTools.map((t) => (
                      <div
                        key={t.tool_id}
                        className="tool-pop-row"
                        draggable
                        onDragStart={(e) => startToolDrag(e, t.tool_id)}
                        onDragEnd={endToolDrag}
                        title={`Drag ${t.name} onto the assistant workspace to split`}
                      >
                        <button
                          type="button"
                          className="tool-pop-open"
                          onClick={async () => {
                            if (!t.connected) {
                              await onToggleConnectTool(t.tool_id, true);
                            }
                            applyMentionScope(t.tool_id);
                          }}
                        >
                          <ToolAppIcon id={t.tool_id} size={16} />
                          <div style={{ minWidth: 0, textAlign: "left" }}>
                            <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink)" }}>
                              {TOOL_SCOPE_META[t.tool_id]?.mention || t.name}
                            </div>
                            <div className="muted" style={{ fontSize: 10.5 }}>
                              {selectedScope === t.tool_id ? "Active filter" : "Ask only this tool"}
                            </div>
                          </div>
                        </button>
                        {selectedScope === t.tool_id && <span className="badge ok" style={{ fontSize: 10 }}>Active</span>}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Side-by-Side Split View Toggle (Claude Duet / ChatGPT Canvas style) */}
              <button
                type="button"
                className={`composer-tools-pill ${splitToolId ? "active" : ""}`}
                onClick={() => {
                  if (splitToolId) {
                    setSplitToolId(null);
                    setSplitSecondToolId(null);
                  } else {
                    setSplitToolId(selectedScope || "all");
                  }
                }}
                title="Open side-by-side Split view across connected tools"
              >
                <SplitColumnsIcon size={13} />
                <span>{splitToolId ? "Close split" : "Split view"}</span>
              </button>
            </div>

            <div className="row" style={{ gap: 8 }}>
              <button
                type="button"
                className="send-circle-btn"
                disabled={loading || (!input.trim() && attachments.length === 0)}
                onClick={() => ask()}
                aria-label="Send"
                title="Send"
              >
                <ArrowUpIcon size={16} />
              </button>
            </div>
          </div>
        </div>
      </div>
      </div>

      {/* Visual Drop Overlay when dragging a tool from chat while Multi-View is closed */}
      {!splitToolId && draggingToolId && (
        <div
          className={`split-drop-overlay ${dropTargetZone === "right" ? "over" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            e.stopPropagation();
            setDropTargetZone("right");
          }}
          onDragLeave={() => setDropTargetZone(null)}
          onDrop={(e) => handleWorkspaceDrop(e, "right")}
        >
          <ToolAppIcon id={draggingToolId} size={28} />
          <div style={{ fontSize: 14, fontWeight: 700, color: "var(--ink)" }}>
            Drop {TOOL_SCOPE_META[draggingToolId]?.label || draggingToolId} here
          </div>
          <div className="muted" style={{ fontSize: 12 }}>
            Splits the assistant answer workspace side-by-side with live tool records
          </div>
        </div>
      )}

      {/* Draggable Vertical Resizer Divider */}
      {splitToolId && (
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize split workspace"
          className={`split-resizer ${resizingSplit ? "dragging" : ""}`}
          onMouseDown={(e) => {
            e.preventDefault();
            setResizingSplit(true);
          }}
        />
      )}

      {/* Adaptive Right Split View Pane (Claude Duet / ChatGPT Workspace Split) */}
      {splitToolId && (
        <aside className="multi-view-panel" aria-label="Split View Workspace">
          {/* Primary Split Pane (Pane 1) */}
          <div
            className={`multi-view-pane-block ${dropTargetZone === "pane1" ? "drop-active" : ""}`}
            onDragOver={(e) => {
              if (draggingToolId) {
                e.preventDefault();
                setDropTargetZone("pane1");
              }
            }}
            onDragLeave={() => dropTargetZone === "pane1" && setDropTargetZone(null)}
            onDrop={(e) => handleWorkspaceDrop(e, "pane1")}
          >
            <div className="between" style={{ padding: "8px 12px", borderBottom: "1px solid var(--line)", gap: 6, flexShrink: 0, flexWrap: "wrap" }}>
              <div className="row" style={{ gap: 6, minWidth: 0, flexWrap: "wrap" }}>
                <ToolAppIcon id={splitToolId} size={15} />
                <span style={{ fontSize: 12.5, fontWeight: 700 }}>
                  {TOOL_SCOPE_META[splitToolId]?.label || splitToolId}
                </span>
                <div className="row" style={{ gap: 4, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className={`filter-pill ${splitToolId === "all" ? "active" : ""}`}
                    style={{ padding: "2px 8px", fontSize: 11 }}
                    onClick={() => setSplitToolId("all")}
                  >
                    All tools
                  </button>
                  {coreTools.map((t) => (
                    <button
                      key={t.tool_id}
                      type="button"
                      draggable
                      onDragStart={(e) => startToolDrag(e, t.tool_id)}
                      onDragEnd={endToolDrag}
                      className={`filter-pill ${splitToolId === t.tool_id ? "active" : ""}`}
                      style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => setSplitToolId(t.tool_id)}
                    >
                      {TOOL_SCOPE_META[t.tool_id]?.short || t.name}
                    </button>
                  ))}
                </div>
              </div>
              <button
                type="button"
                className="icon-btn"
                aria-label="Close primary split pane"
                title="Close split pane"
                onClick={() => {
                  if (splitSecondToolId) {
                    setSplitToolId(splitSecondToolId);
                    setSplitSecondToolId(null);
                  } else {
                    setSplitToolId(null);
                  }
                }}
              >
                <CloseIcon size={14} />
              </button>
            </div>
            <div style={{ flex: 1, minHeight: 0, overflowY: "auto", overflowX: "hidden", padding: "10px 12px", display: "grid", gap: 10, alignContent: "start" }}>
              {renderToolWorkspaceBody(splitToolId)}
            </div>
          </div>

          {/* Optional Parallel 2nd Tool Pane (Pane 2) */}
          {splitSecondToolId ? (
            <div
              className={`multi-view-pane-block ${dropTargetZone === "pane2" ? "drop-active" : ""}`}
              style={{ borderBottom: 0 }}
              onDragOver={(e) => {
                if (draggingToolId) {
                  e.preventDefault();
                  setDropTargetZone("pane2");
                }
              }}
              onDragLeave={() => dropTargetZone === "pane2" && setDropTargetZone(null)}
              onDrop={(e) => handleWorkspaceDrop(e, "pane2")}
            >
              <div className="between" style={{ padding: "8px 12px", borderBottom: "1px solid var(--line)", gap: 6, flexShrink: 0, flexWrap: "wrap" }}>
                <div className="row" style={{ gap: 6, minWidth: 0 }}>
                  <ToolAppIcon id={splitSecondToolId} size={15} />
                  <span style={{ fontSize: 12.5, fontWeight: 700 }}>
                    {TOOL_SCOPE_META[splitSecondToolId]?.label || splitSecondToolId}
                  </span>
                  <div className="row" style={{ gap: 4, flexWrap: "wrap" }}>
                    {coreTools
                      .filter((t) => t.tool_id !== splitToolId)
                      .map((t) => (
                        <button
                          key={t.tool_id}
                          type="button"
                          className={`filter-pill ${splitSecondToolId === t.tool_id ? "active" : ""}`}
                          style={{ padding: "2px 8px", fontSize: 11 }}
                          onClick={() => setSplitSecondToolId(t.tool_id)}
                        >
                          {TOOL_SCOPE_META[t.tool_id]?.short || t.name}
                        </button>
                      ))}
                  </div>
                </div>
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="Close second split pane"
                  title="Close 2nd tool pane"
                  onClick={() => setSplitSecondToolId(null)}
                >
                  <CloseIcon size={14} />
                </button>
              </div>
              <div style={{ flex: 1, minHeight: 0, overflowY: "auto", overflowX: "hidden", padding: "10px 12px", display: "grid", gap: 10, alignContent: "start" }}>
                {renderToolWorkspaceBody(splitSecondToolId)}
              </div>
            </div>
          ) : (
            <div
              className={`multi-view-drop-footer ${dropTargetZone === "pane2" ? "over" : ""}`}
              onDragOver={(e) => {
                if (draggingToolId) {
                  e.preventDefault();
                  setDropTargetZone("pane2");
                }
              }}
              onDragLeave={() => dropTargetZone === "pane2" && setDropTargetZone(null)}
              onDrop={(e) => handleWorkspaceDrop(e, "pane2")}
            >
              <span className="muted" style={{ fontSize: 11.5 }}>
                {draggingToolId
                  ? `Drop ${TOOL_SCOPE_META[draggingToolId]?.short || draggingToolId} here to open a 2nd parallel tool`
                  : "Drag a tool from chat here to compare 2 tools side-by-side:"}
              </span>
              <div className="row" style={{ gap: 4, flexWrap: "wrap" }}>
                {coreTools
                  .filter((t) => t.tool_id !== splitToolId)
                  .map((t) => (
                    <button
                      key={t.tool_id}
                      type="button"
                      className="filter-pill"
                      style={{ padding: "2px 8px", fontSize: 11, display: "inline-flex", alignItems: "center", gap: 4 }}
                      onClick={() => setSplitSecondToolId(t.tool_id)}
                    >
                      <ToolAppIcon id={t.tool_id} size={11} />
                      <span>+ {TOOL_SCOPE_META[t.tool_id]?.short || t.name}</span>
                    </button>
                  ))}
              </div>
            </div>
          )}
        </aside>
      )}

      {selectedCite && (
        <DocumentInspectorPane
          actor={actor}
          selectedCite={selectedCite}
          docData={docData}
          loading={docLoading}
          onInspectCite={inspectCitation}
          onStateChanged={onStateChanged}
          onClose={() => {
            setSelectedCite(null);
            setDocData(null);
          }}
        />
      )}
      {activeArtifact && (
        <ArtifactInspectorPane
          artifact={activeArtifact}
          onClose={() => setActiveArtifact(null)}
        />
      )}
    </div>
  );
}
