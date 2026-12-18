"use client";
import { useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";
import { githubEmptyText, pullBadge, runBadge } from "@/lib/github";
import type {
  ApprovalDoc,
  ArtifactSpec,
  StudioArtifact,
  AskResponse,
  CalendarMeeting,
  ChatAttachment,
  ChatMessage,
  ChatSession,
  DocumentInspectResult,
  GitHubData,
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
  GripIcon,
  MaximizeIcon,
  MinimizeIcon,
  MoreDotsIcon,
  PlusIcon,
  SplitChatIcon,
  SplitColumnsIcon,
  SwapIcon,
  ToolAppIcon,
} from "./AppIcons";
import { ArtifactInspectorPane } from "./ArtifactInspectorPane";
import { StudioPane } from "./StudioPane";
import { DocumentInspectorPane } from "./DocumentInspectorPane";
import { ActionReviewCard } from "./ActionReviewCard";
import { MicButton, useVoiceInput } from "./VoiceControls";

function userInitials(name: string): string {
  const words = name.replace(/[^A-Za-z0-9 ]+/g, " ").trim().split(/\s+/);
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  return name.slice(0, 2).toUpperCase() || "U";
}

// A link's address may hold spaces and one level of brackets (SharePoint paths such as "Datapack_(PRR)/My file.docx").
const LINK_SRC = String.raw`\[[^\]\n]{1,300}\]\(https:\/\/(?:[^()\n]|\([^()\n]*\))+\)`;
const INLINE = new RegExp(String.raw`(\*\*(?:[^*]|\*(?!\*))+\*\*|${LINK_SRC}|` + "`[^`\\n]+`" + String.raw`|(?<![\w*])_[^_\n]+_(?![\w*]))`, "g");
const LINK_ONE = new RegExp(String.raw`^\[([^\]]+)\]\((https:\/\/(?:[^()\n]|\([^()\n]*\))+)\)$`);

/** A safe href: spaces and other unsafe characters encoded, already-encoded parts left alone. */
function safeHref(url: string): string {
  try {
    return encodeURI(decodeURI(url.trim()));
  } catch {
    return encodeURI(url.trim());
  }
}

// "\\*" and friends are literal characters (a Teams message's own text): kept out of the inline patterns, shown as typed.
const ESCAPED: Record<string, string> = { "*": "\uE001", _: "\uE002", "[": "\uE003", "]": "\uE004", "|": "\uE005", "\\": "\uE006" };
const UNESCAPE = new RegExp(`[${Object.values(ESCAPED).join("")}]`, "g");
const BACK: Record<string, string> = Object.fromEntries(Object.entries(ESCAPED).map(([k, v]) => [v, k]));
function protectEscapes(t: string): string {
  return t.replace(/\\([*_[\]|\\])/g, (_m, c: string) => ESCAPED[c] ?? c);
}
function plain(t: string): string {
  return t.replace(UNESCAPE, (c) => BACK[c] ?? c);
}

function renderFormattedText(text: string, keyPrefix = ""): React.ReactNode[] {
  // Inline markdown only: **bold** (may contain links), [label](https://...), _italic_ and `code`.
  return protectEscapes(text).split(INLINE).map((part, i) => {
    const key = `${keyPrefix}${i}`;
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={key}>{renderFormattedText(part.slice(2, -2), `${key}-`)}</strong>;
    }
    const link = LINK_ONE.exec(part);
    if (link) {
      return (
        <a key={key} href={safeHref(link[2])} target="_blank" rel="noopener noreferrer" className="cite-link text-link">
          {plain(link[1])}
        </a>
      );
    }
    if (/^`[^`]+`$/.test(part)) return <code key={key} className="mono">{plain(part.slice(1, -1))}</code>;
    if (/^_[^_]+_$/.test(part)) return <em key={key} className="muted">{renderFormattedText(part.slice(1, -1), `${key}-`)}</em>;
    return <span key={key}>{plain(part)}</span>;
  });
}

/** Block layout for answers: "- " lines become a real list (wrapped lines keep their indent), ``` fences stay
 *  preformatted, blank lines separate paragraphs. Nothing is laid out with raw spaces, so narrow screens wrap cleanly. */
function renderAnswer(text: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  const lines = text.replace(/\r/g, "").split("\n");
  let i = 0;
  let k = 0;
  while (i < lines.length) {
    const ln = lines[i];
    if (/^```/.test(ln)) {
      const lang = ln.replace(/^```/, "").trim();
      const body: string[] = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) body.push(lines[i++]);
      i++;
      const card = lang === "teams-message" ? parseTeamsMessage(body.join("\n")) : null;
      out.push(card ? <TeamsMessageCard key={k++} m={card} /> : <pre key={k++} className="answer-pre">{body.join("\n")}</pre>);
    } else if (/^\s*\|.*\|\s*$/.test(ln)) {
      const rows: string[][] = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        const cells = protectEscapes(lines[i].trim()).slice(1, -1).split("|").map((c) => c.trim());
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells);
        i++;
      }
      out.push(
        <div key={k++} className="answer-table-wrap">
          <table className="answer-table">
            <tbody>
              {rows.map((r, j) => (
                <tr key={j}>{r.map((c, n) => <td key={n}>{renderFormattedText(plain(c).replace(/([*_[\]|\\])/g, "\\$1"), `${k}-${j}-${n}-`)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    } else if (/^>\s?/.test(ln)) {
      const quoted: string[] = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) quoted.push(lines[i++].replace(/^>\s?/, ""));
      out.push(<blockquote key={k++} className="answer-quote">{renderAnswer(quoted.join("\n"))}</blockquote>);
    } else if (/^\s*[-•]\s+/.test(ln)) {
      const items: string[] = [];
      while (i < lines.length && (/^\s*[-•]\s+/.test(lines[i]) || (items.length && /^\s{2,}\S/.test(lines[i])))) {
        if (/^\s*[-•]\s+/.test(lines[i])) items.push(lines[i].replace(/^\s*[-•]\s+/, ""));
        else items[items.length - 1] += " " + lines[i].trim();
        i++;
      }
      out.push(<ul key={k++} className="answer-list">{items.map((t, j) => <li key={j}>{renderFormattedText(t, `${k}-${j}-`)}</li>)}</ul>);
    } else if (!ln.trim()) {
      i++;
    } else {
      const para: string[] = [];
      while (i < lines.length && lines[i].trim() && !/^\s*[-•]\s+/.test(lines[i]) && !/^```/.test(lines[i])
             && !/^>\s?/.test(lines[i]) && !/^\s*\|.*\|\s*$/.test(lines[i])) para.push(lines[i++]);
      out.push(
        <p key={k++} className="answer-p">
          {para.map((t, j) => <span key={j}>{j > 0 && <br />}{renderFormattedText(t, `${k}-${j}-`)}</span>)}
        </p>
      );
    }
  }
  return out;
}

type TeamsSnapshot = { from: string; when: string; where: string; url: string; body: string; attachments: string[] };

function parseTeamsMessage(raw: string): TeamsSnapshot | null {
  try {
    const v = JSON.parse(raw) as Partial<TeamsSnapshot>;
    if (!v || typeof v.from !== "string" || typeof v.body !== "string") return null;
    return { from: v.from, when: String(v.when ?? ""), where: String(v.where ?? ""), url: String(v.url ?? ""), body: v.body,
             attachments: Array.isArray(v.attachments) ? v.attachments.map(String).slice(0, 6) : [] };
  } catch {
    return null;
  }
}

/** A Teams message as it looked when it was sent: shown only when the person asks for a screenshot or snapshot of it. */
function TeamsMessageCard({ m }: { m: TeamsSnapshot }) {
  return (
    <figure className="teams-card" aria-label={`Teams message from ${m.from}`}>
      <div className="teams-card-head">
        <span className="teams-card-avatar" aria-hidden>{userInitials(m.from)}</span>
        <div className="teams-card-meta">
          <strong>{m.from}</strong>
          <span className="muted">{[m.when, m.where].filter(Boolean).join(" · ")}</span>
        </div>
      </div>
      <div className="teams-card-body answer-body">{renderAnswer(m.body)}</div>
      {m.attachments.length > 0 && <div className="teams-card-atts muted">Attachments: {m.attachments.join(", ")}</div>}
      {/^https:\/\//.test(m.url) && (
        <a className="cite-link text-link teams-card-link" href={safeHref(m.url)} target="_blank" rel="noopener noreferrer">Open in Teams</a>
      )}
    </figure>
  );
}

const TOOL_SCOPE_META: Record<string, { label: string; short: string; mention: string; hint: string }> = {
  all: { label: "All tools", short: "All", mention: "@All tools", hint: "Search across all connected apps" },
  m365: { label: "Microsoft 365", short: "M365", mention: "@Microsoft 365", hint: "Released docs, Word revisions & approvals" },
  teams: { label: "Microsoft Teams", short: "Teams", mention: "@Teams", hint: "Channel updates, @mentions & booked calls" },
  waypoint: { label: "WayPoint", short: "WayPoint", mention: "@WayPoint", hint: "Requirements, milestones & Change Requests" },
  github: { label: "GitHub", short: "GitHub", mention: "@GitHub", hint: "Live pull requests, issues & Actions runs" },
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

const LIVE_APP_SOURCE = /^(teams|outlook|github|gh|calendar|chat):/i;

/** Sources are only real documents (files, specs, ICDs, WayPoint items), never live app lookups. */
function docSources(res: AskResponse): string[] {
  return (res.sources || []).filter((src) => {
    if (LIVE_APP_SOURCE.test(src)) return false;
    const card = res.source_cards?.find((c) => c.cite === src);
    const kind = `${card?.tool_id || ""} ${card?.kind || ""}`.toLowerCase();
    return !/(teams|github|calendar|outlook)/.test(kind);
  });
}

export function AskAndPlanConsole({
  actor,
  profileName,
  profileAvatar,
  messages,
  sessions = [],
  splitSessionId = null,
  sessionId = null,
  onSplitSessionChange,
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
  github,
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
  sessions?: ChatSession[];
  splitSessionId?: string | null;
  sessionId?: string | null;
  onSplitSessionChange?: (sid: string | null) => void;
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
  github?: GitHubData;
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
  const [studioArt, setStudioArt] = useState<StudioArtifact | null>(null);
  const [splitToolId, setSplitToolId] = useState<string | null>(null);
  const [splitSecondToolId, setSplitSecondToolId] = useState<string | null>(null);
  const [draggingToolId, setDraggingToolId] = useState<string | null>(null);
  const [externalDragActive, setExternalDragActive] = useState(false);
  const [dropTargetZone, setDropTargetZone] = useState<"right" | "pane1" | "pane2" | null>(null);
  const [chatSplitPct, setChatSplitPct] = useState<number>(54);
  const [resizingSplit, setResizingSplit] = useState(false);
  const [focusedPane, setFocusedPane] = useState<"left" | "right">("left");
  const [splitReversed, setSplitReversed] = useState(false);
  const [splitMaximized, setSplitMaximized] = useState(false);
  const [splitDotsOpen, setSplitDotsOpen] = useState(false);
  const [splitMiniInput, setSplitMiniInput] = useState("");
  const [splitAttachments, setSplitAttachments] = useState<ChatAttachment[]>([]);
  const [splitToolMessages, setSplitToolMessages] = useState<Record<string, ChatMessage[]>>({});
  const [splitDraftMsgs, setSplitDraftMsgs] = useState<ChatMessage[]>([]);
  const [splitChatLoading, setSplitChatLoading] = useState(false);
  const [splitError, setSplitError] = useState("");
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);
  const [sentDrafts, setSentDrafts] = useState<Record<string, string>>({});
  const [editingIdx, setEditingIdx] = useState<number | null>(null);
  const [editingText, setEditingText] = useState("");
  const [teamMembers, setTeamMembers] = useState<{ user_id: string; handle: string; name: string; role: string }[]>([]);
  const [attachOpen, setAttachOpen] = useState(false);
  const [toolsPopoverOpen, setToolsPopoverOpen] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const splitFileInputRef = useRef<HTMLInputElement | null>(null);
  const splitLayoutRef = useRef<HTMLDivElement | null>(null);
  const splitDotsRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  // Recent turns (plain text only) so the model can resolve follow-ups like "explain more" or "the second one".
  const historyFor = (msgs: ChatMessage[]) =>
    msgs.slice(-10).map((m) => ({ role: m.who === "me" ? "user" : "assistant", text: m.who === "me" ? m.text || "" : m.res?.answer || "" }))
      .filter((h) => h.text.trim());

  // One id per conversation, so follow-ups resolve against what this chat is about (shared session state).
  const [conversationId, setConversationId] = useState(() => `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`);
  useEffect(() => {
    // Only a genuinely new chat gets a new id; a draft that is saved keeps its id (the server links the two).
    if (sessionId === null) setConversationId(`c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`);
  }, [sessionId]);

  // Mic: interim words show in the box; the final transcript runs straight through the OS loop.
  const voice = useVoiceInput(
    actor.user_id,
    (t) => setInput(t),
    (text) => {
      setInput("");
      void ask(text, "voice");
    }
  );
  const splitInputRef = useRef<HTMLTextAreaElement | null>(null);
  const attachRef = useRef<HTMLDivElement | null>(null);
  const toolsRef = useRef<HTMLDivElement | null>(null);
  const atRef = useRef<HTMLDivElement | null>(null);
  const scrollBottomRef = useRef<HTMLDivElement | null>(null);
  const splitBottomRef = useRef<HTMLDivElement | null>(null);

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
    const el = splitInputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [splitMiniInput]);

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
      if (splitDotsRef.current && !splitDotsRef.current.contains(e.target as Node)) {
        setSplitDotsOpen(false);
      }
    }
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, []);

  useEffect(() => {
    if (splitSessionId) {
      setSplitToolId("chat");
      setSplitSecondToolId(null);
      setFocusedPane("right");
    }
  }, [splitSessionId]);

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
    setExternalDragActive(false);
    setDropTargetZone(null);
  }

  function isWorkspaceDragEvent(e: React.DragEvent): boolean {
    if (draggingToolId) return true;
    const types = Array.from(e.dataTransfer?.types || []);
    return types.includes("text/cosmo-tool") || types.includes("text/cosmo-session");
  }

  function extractDroppedTool(e: React.DragEvent): string | null {
    const raw =
      e.dataTransfer.getData("text/cosmo-tool") ||
      e.dataTransfer.getData("text/plain") ||
      draggingToolId ||
      "";
    const cleaned = raw.trim();
    return ["all", "waypoint", "m365", "teams", "github"].includes(cleaned) ? cleaned : null;
  }

  function handleWorkspaceDrop(e: React.DragEvent, target: "right" | "pane1" | "pane2") {
    e.preventDefault();
    e.stopPropagation();
    const droppedSession = e.dataTransfer.getData("text/cosmo-session").trim();
    const droppedTool = extractDroppedTool(e);
    endToolDrag();
    setToolsPopoverOpen(false);

    if (droppedSession) {
      onSplitSessionChange?.(droppedSession);
      setSplitToolId("chat");
      setSplitSecondToolId(null);
      setFocusedPane("right");
      return;
    }
    if (!droppedTool) return;
    if (target === "pane2" && splitToolId && splitToolId !== "chat") {
      setSplitSecondToolId(droppedTool === splitToolId ? null : droppedTool);
      setFocusedPane("right");
      return;
    }
    if (splitSecondToolId === droppedTool) {
      setSplitSecondToolId(null);
    }
    setSplitToolId(droppedTool);
    setFocusedPane("right");
  }

  const splitSessionObj = splitSessionId ? sessions.find((s) => s.session_id === splitSessionId) || null : null;
  const splitChatMessages =
    splitToolId === "chat"
      ? splitSessionObj
        ? splitSessionObj.messages
        : splitDraftMsgs
      : splitToolId
      ? splitToolMessages[splitToolId] || []
      : [];

  useEffect(() => {
    splitBottomRef.current?.scrollIntoView({ behavior: "auto" });
  }, [splitChatMessages.length, splitChatLoading]);

  async function submitSplitMiniPrompt() {
    const rawMsg = splitMiniInput.trim();
    const activeAtts = splitAttachments;
    if ((!rawMsg && activeAtts.length === 0) || splitChatLoading || !splitToolId) return;

    const clean =
      rawMsg || `Analyze attached file${activeAtts.length > 1 ? "s" : ""}: ${activeAtts.map((a) => a.name).join(", ")}`;
    const persistedAtts = activeAtts.map((a) => ({
      name: a.name,
      mime: a.mime,
      size: a.size,
      data: "",
      previewUrl: a.previewUrl,
    }));

    setSplitMiniInput("");
    setSplitAttachments([]);
    setSplitError("");
    setSplitChatLoading(true);

    if (splitToolId === "chat") {
      const nextWithUser: ChatMessage[] = [...splitChatMessages, { who: "me", text: clean, attachments: persistedAtts }];
      if (!splitSessionObj) setSplitDraftMsgs(nextWithUser);
      try {
        let sid = splitSessionObj?.session_id || null;
        if (!sid) {
          const created = await apiPost<ChatSession>("/api/chats/create", {
            user: actor.user_id,
            title: clean.slice(0, 48),
            messages: nextWithUser,
          });
          sid = created.session_id;
          onSplitSessionChange?.(sid);
        } else {
          await apiPost<ChatSession>("/api/chats/update", {
            user: actor.user_id,
            session_id: sid,
            messages: nextWithUser,
          });
        }
        const res = await apiPost<AskResponse>("/api/chat", {
          user: actor.user_id,
          message: clean,
          tool_scope: "all",
          use_llm: true,
          session_id: sid,
          tz_offset_min: new Date().getTimezoneOffset(),
          attachments: activeAtts.map((a) => ({ name: a.name, mime: a.mime, size: a.size, data: a.data })),
        });
        const finalMsgs: ChatMessage[] = [...nextWithUser, { who: "bot", res }];
        await apiPost<ChatSession>("/api/chats/update", {
          user: actor.user_id,
          session_id: sid,
          messages: finalMsgs,
        });
        setSplitDraftMsgs([]);
        onStateChanged();
      } catch (e) {
        setSplitError(e instanceof Error ? e.message : "Split chat failed");
      } finally {
        setSplitChatLoading(false);
      }
      return;
    }

    // Independent Window 2 conversation scoped strictly to splitToolId (never touches Window 1!)
    const targetTool = splitToolId;
    const withUser: ChatMessage[] = [
      ...(splitToolMessages[targetTool] || []),
      { who: "me", text: clean, tool_scope: targetTool, attachments: persistedAtts },
    ];
    setSplitToolMessages((prev) => ({ ...prev, [targetTool]: withUser }));
    try {
      const res = await apiPost<AskResponse>("/api/chat", {
        user: actor.user_id,
        message: clean,
        tool_scope: targetTool,
        use_llm: true,
        session_id: `${sessionId || conversationId}-${targetTool}`,
        tz_offset_min: new Date().getTimezoneOffset(),
        attachments: activeAtts.map((a) => ({ name: a.name, mime: a.mime, size: a.size, data: a.data })),
      });
      setSplitToolMessages((prev) => ({
        ...prev,
        [targetTool]: [...withUser, { who: "bot", res }],
      }));
      onStateChanged();
    } catch (e) {
      setSplitError(e instanceof Error ? e.message : "Request failed in split window");
    } finally {
      setSplitChatLoading(false);
    }
  }

  function renderToolWorkspaceBody(toolId: string) {
    if (toolId === "all") {
      const pendingCrs = crs.filter((c) => c.status === "Pre-Staged" || c.status === "Pending");
      const ghPulls = github?.pulls.items ?? [];
      const ghIssues = github?.issues.items ?? [];
      return (
        <>
          <div style={{ fontSize: 12.5, fontWeight: 700 }}>
            Split workspace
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

            {/* GitHub summary (live) */}
            <div style={{ padding: "9px 11px", borderRadius: 9, border: "1px solid var(--line)", background: "var(--bg-subtle)", display: "grid", gap: 5 }}>
              <div className="between" style={{ gap: 8 }}>
                <span className="row" style={{ gap: 6, fontWeight: 700, fontSize: 12.5 }}>
                  <ToolAppIcon id="github" size={14} />
                  <span>GitHub{github?.pulls.repo ? ` · ${github.pulls.repo}` : ""}</span>
                </span>
                <button type="button" className="filter-pill" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => setSplitToolId("github")}>
                  {ghPulls.length} open PR · {ghIssues.length} issue
                </button>
              </div>
              {github && (github.pulls.error || !github.pulls.configured) && (
                <div className="muted" style={{ fontSize: 12 }}>{githubEmptyText(github.pulls, "pull requests")}</div>
              )}
              {ghPulls.slice(0, 2).map((p) => (
                <div key={p.number} className="between" style={{ fontSize: 12, gap: 6 }}>
                  <a href={p.html_url ?? undefined} target="_blank" rel="noreferrer" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    <b className="mono">#{p.number}</b> · {p.title}
                  </a>
                  <span className={`badge ${pullBadge(p).cls}`} style={{ fontSize: 10 }}>{pullBadge(p).label}</span>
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
          GitHub{github?.pulls.repo ? ` · ${github.pulls.repo}` : ""} ({github?.pulls.items.length ?? 0} open PRs · {github?.issues.items.length ?? 0} issues · {github?.runs.items.length ?? 0} recent runs)
        </div>
        {github && (github.pulls.error || !github.pulls.configured) && (
          <div className="muted" style={{ fontSize: 12 }}>{githubEmptyText(github.pulls, "pull requests")}</div>
        )}
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>Ref</th>
                <th>Title</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {(github?.pulls.items ?? []).map((p) => (
                <tr key={`pr-${p.number}`}>
                  <td className="mono"><a href={p.html_url ?? undefined} target="_blank" rel="noreferrer"><b>PR #{p.number}</b></a></td>
                  <td>{p.title} <span className="muted">({p.head_ref} → {p.base_ref})</span></td>
                  <td><span className={`badge ${pullBadge(p).cls}`}>{pullBadge(p).label}</span></td>
                </tr>
              ))}
              {(github?.issues.items ?? []).map((iss) => (
                <tr key={`is-${iss.number}`}>
                  <td className="mono"><a href={iss.html_url ?? undefined} target="_blank" rel="noreferrer"><b>#{iss.number}</b></a></td>
                  <td>{iss.title}</td>
                  <td><span className="badge">{iss.state}</span></td>
                </tr>
              ))}
              {(github?.runs.items ?? []).slice(0, 5).map((r) => (
                <tr key={`run-${r.id}`}>
                  <td className="mono"><a href={r.html_url ?? undefined} target="_blank" rel="noreferrer"><b>Run #{r.run_number}</b></a></td>
                  <td>{r.name} <span className="muted">on {r.branch}</span></td>
                  <td><span className={`badge ${runBadge(r).cls}`}>{runBadge(r).label}</span></td>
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
        session_id: sessionId || conversationId,
        conversation_id: conversationId,
        history: historyFor(prior),
        tz_offset_min: new Date().getTimezoneOffset(),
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
        fallback_owner: "the document owner in SharePoint",
      });
    } finally {
      setDocLoading(false);
    }
  }

  async function handleFilesPicked(files: FileList | null, forSplit = false) {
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
    if (forSplit) {
      setSplitAttachments((prev) => [...prev, ...next].slice(0, 4));
    } else {
      setAttachments((prev) => [...prev, ...next].slice(0, 4));
    }
  }

  function renderBotAnswerBody(res: AskResponse) {
    return (
      <>
        {res.tool_steps && res.tool_steps.length > 0 && (
          <details className="claude-trace">
            <summary className="muted" style={{ cursor: "pointer", fontSize: 12, fontWeight: 600 }}>
              {Array.from(new Set(res.tool_steps.map((s) => s.tool))).join(", ")} · {(res.recall_ms / 1000).toFixed(1)} s
            </summary>
            <div style={{ marginTop: 6 }}>
              {res.tool_steps.map((st) => (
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
                    <span className="muted" style={{ fontSize: 11 }}>
                      {st.detail}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </details>
        )}

        {res.special_state === "access_restricted" && (
          <div className="card card-bad" style={{ marginBottom: 8 }}>
            <div className="badge bad" style={{ marginBottom: 6 }}>Not available</div>
            <div style={{ fontSize: 14, lineHeight: 1.55 }}>
              {res.answer ? renderFormattedText(res.answer) : "You don\u2019t have access to this. Ask the owner."}
            </div>
            {res.fallback_owner && (
              <div className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>
                Owner: {res.fallback_owner}
              </div>
            )}
          </div>
        )}

        {res.special_state === "dont_know" && (
          <div className="card" style={{ marginBottom: 8 }}>
            <div className="badge warn" style={{ marginBottom: 6 }}>I don&apos;t know</div>
            <div className="answer-body" style={{ fontSize: 14, lineHeight: 1.55 }}>{renderAnswer(res.answer)}</div>
            {res.topic_owner && (
              <div className="muted" style={{ fontSize: 12.5, marginTop: 6 }}>
                Suggested owner: <b>{res.topic_owner}</b>
              </div>
            )}
          </div>
        )}

        {res.special_state !== "access_restricted" && res.special_state !== "dont_know" && (
          <div className="answer-body">{renderAnswer(res.answer)}</div>
        )}

        {res.draft && (
          <div className="draft-action-card">
            <div className="between" style={{ marginBottom: 6 }}>
              <b style={{ fontSize: 13.5 }}>{res.draft.title}</b>
              <span className={`badge ${sentDrafts[res.draft.draft_id] ? "ok" : "warn"}`}>
                {sentDrafts[res.draft.draft_id] || res.draft.status}
              </span>
            </div>
            <div className="muted" style={{ fontSize: 12.5, marginBottom: 8 }}>
              Target: <span className="mono">{res.draft.target}</span> · {res.draft.summary}
            </div>
            <div className="between">
              <span className="muted" style={{ fontSize: 11.5 }}>
                Approvals run in {res.draft.approval_channel}
              </span>
              <button
                type="button"
                className="btn btn-primary"
                style={{ fontSize: 12 }}
                disabled={Boolean(sentDrafts[res.draft.draft_id])}
                onClick={() =>
                  handleSendForApproval(
                    res.draft!.draft_id,
                    res.draft!.title,
                    res.draft!.target,
                    res.draft!.summary
                  )
                }
              >
                {sentDrafts[res.draft.draft_id] ? "Sent for approval" : "Send for approval"}
              </button>
            </div>
          </div>
        )}

        {res.translation?.status === "unavailable" && (
          <div className="muted" style={{ fontSize: 11.5, marginTop: 6 }}>Translation isn&apos;t available right now, so this is in the original language.</div>
        )}

        {res.os_action && res.os_action.tier !== "READ" && <ActionReviewCard action={res.os_action} />}

        {res.studio_artifact && (
          <div className="artifact-launch-card">
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 700, fontSize: 13 }}>{res.studio_artifact.title}</div>
              <div className="muted" style={{ fontSize: 11.5 }}>
                {({ docs: "Doc", slides: "Slides", dashboard: "Dashboard", web: "Web preview" } as Record<string, string>)[res.studio_artifact.type]}
                {" · "}version {res.studio_artifact.version}
              </div>
            </div>
            <button type="button" className="btn" style={{ fontSize: 12, flexShrink: 0 }} onClick={() => setStudioArt(res.studio_artifact!)}>
              Open in Studio
            </button>
          </div>
        )}

        {res.artifact && (
          <div className="artifact-launch-card">
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 700, fontSize: 13 }}>{res.artifact.title}</div>
              <div className="muted" style={{ fontSize: 11.5 }}>{res.artifact.subtitle}</div>
            </div>
            <button
              type="button"
              className="btn"
              style={{ fontSize: 12, flexShrink: 0 }}
              onClick={() => setActiveArtifact(res.artifact!)}
            >
              Preview matrix
            </button>
          </div>
        )}

        {docSources(res).length > 0 && (
          <div style={{ marginTop: 10 }}>
            <div className="sources-bar" style={{ marginTop: 0 }}>
              <span className="sources-label">Sources:</span>
              {docSources(res).map((src) => {
                const card = res.source_cards?.find((c) => c.cite === src);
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
                    <span>{card?.label || src}</span>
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
      </>
    );
  }

  async function ask(qText?: string, inputMode: "voice" | "text" = "text") {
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
        tz_offset_min: new Date().getTimezoneOffset(),
        input_mode: inputMode,
        session_id: sessionId || conversationId,
        conversation_id: conversationId,
        history: historyFor(messages),
        attachments: activeAtts.map((a) => ({ name: a.name, mime: a.mime, size: a.size, data: a.data })),
        studio_artifact: studioArt ? { type: studioArt.type, artifact_id: studioArt.artifact_id } : undefined,
      });
      if (res.data_mode) {
        onDataModeChange(res.data_mode);
      }
      if (res.studio_artifact) setStudioArt(res.studio_artifact);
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

  const isDragOverLayout = Boolean(draggingToolId) || externalDragActive;

  return (
    <div
      ref={splitLayoutRef}
      className={`claude-split-layout ${splitToolId ? "has-split" : ""} ${splitReversed ? "split-reversed" : ""}`}
      onDragEnter={(e) => {
        if (isWorkspaceDragEvent(e)) {
          e.preventDefault();
          setExternalDragActive(true);
        }
      }}
      onDragOver={(e) => {
        if (isWorkspaceDragEvent(e)) {
          e.preventDefault();
          setExternalDragActive(true);
          if (!splitToolId) setDropTargetZone("right");
        }
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) {
          setExternalDragActive(false);
          setDropTargetZone(null);
        }
      }}
      onDrop={(e) => {
        if (!splitToolId) {
          handleWorkspaceDrop(e, "right");
        } else {
          endToolDrag();
        }
      }}
    >
      <div
        className={`claude-chat-col ${splitToolId && focusedPane === "left" ? "pane-focused" : ""}`}
        style={
          splitToolId && splitMaximized
            ? { display: "none" }
            : splitToolId
            ? { flex: `0 0 ${chatSplitPct}%`, width: `${chatSplitPct}%` }
            : undefined
        }
        onMouseDown={() => splitToolId && setFocusedPane("left")}
      >
        <div className="claude-scroll">
          <div className="claude-inner">
          {messages.length === 0 && (
            <div className="claude-empty">
              <h2 style={{ margin: "0 0 6px", fontSize: 22, fontWeight: 700, letterSpacing: "-0.02em" }}>
                Cosmo Assistant
              </h2>
              <p className="muted" style={{ margin: "0 0 16px", fontSize: 13 }}>
                Ask a question across Microsoft 365, Teams, WayPoint, and GitHub — or view a daily brief.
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
              if (isEditing) {
                return (
                  <div key={idx} className="user-turn-shell editing">
                    <div className="msg-turn-user editing">
                      <div style={{ display: "grid", gap: 10 }}>
                        <textarea
                          className="msg-edit-textarea"
                          rows={2}
                          value={editingText}
                          autoFocus
                          onFocus={(e) => {
                            e.currentTarget.style.height = "auto";
                            e.currentTarget.style.height = `${Math.min(e.currentTarget.scrollHeight, 220)}px`;
                          }}
                          onChange={(e) => {
                            setEditingText(e.target.value);
                            e.target.style.height = "auto";
                            e.target.style.height = `${Math.min(e.target.scrollHeight, 220)}px`;
                          }}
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
                        <div className="row" style={{ gap: 8, justifyContent: "flex-end" }}>
                          <button
                            type="button"
                            className="btn"
                            style={{ height: 30, fontSize: 12.5, borderRadius: 999, padding: "0 14px" }}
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
                            style={{ height: 30, fontSize: 12.5, borderRadius: 999, padding: "0 16px" }}
                            disabled={!editingText.trim() || loading}
                            onClick={() => saveEditedMessage(idx)}
                          >
                            Send
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                );
              }
              return (
                <div key={idx} className={`user-turn-shell ${otherSender ? "has-other-sender" : ""}`}>
                  <div className="user-turn-bubble-wrap">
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
                    <div className={`msg-turn-user ${otherSender ? "has-other-sender" : "claude-self"}`}>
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

                      <div className="turn-body-text" style={{ paddingLeft: 0 }}>
                        {entry.text}
                      </div>
                    </div>
                  </div>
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
                    {renderBotAnswerBody(entry.res)}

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

          {voice.error && <div className="muted" style={{ fontSize: 11.5, padding: "2px 12px" }}>{voice.error}</div>}
          <div className="claude-input-row">
            <textarea
              ref={inputRef}
              rows={1}
              className="claude-input"
              placeholder={
                selectedScope === "all"
                  ? "Ask Cosmo Assistant anything…"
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

              {/* Single Connected Tool Filter Pill (Draggable + Individual Draggable Icons) */}
              <div ref={toolsRef} style={{ position: "relative" }}>
                <div
                  role="button"
                  tabIndex={0}
                  className="composer-tools-pill"
                  onClick={() => {
                    setToolsPopoverOpen(!toolsPopoverOpen);
                    setAttachOpen(false);
                    setAtMenuOpen(false);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setToolsPopoverOpen(!toolsPopoverOpen);
                    }
                  }}
                  title="Click to scope tool, or drag any tool icon onto the workspace to open a Split window"
                >
                  <span className="tool-mini-stack">
                    {selectedScope === "all" ? (
                      coreTools.slice(0, 4).map((t) => (
                        <span
                          key={t.tool_id}
                          draggable
                          onDragStart={(e) => {
                            e.stopPropagation();
                            startToolDrag(e, t.tool_id);
                          }}
                          onDragEnd={endToolDrag}
                          style={{ opacity: t.connected ? 1 : 0.4, cursor: "grab", display: "inline-flex" }}
                          title={`Drag ${t.name} to open a Split window`}
                        >
                          <ToolAppIcon id={t.tool_id} size={13} />
                        </span>
                      ))
                    ) : (
                      <span
                        draggable
                        onDragStart={(e) => {
                          e.stopPropagation();
                          startToolDrag(e, selectedScope);
                        }}
                        onDragEnd={endToolDrag}
                        style={{ cursor: "grab", display: "inline-flex" }}
                        title={`Drag ${scopeMeta.label} to open a Split window`}
                      >
                        <ToolAppIcon id={selectedScope} size={13} />
                      </span>
                    )}
                  </span>
                  <span>
                    {selectedScope === "all" ? `All tools (${connectedCount})` : scopeMeta.mention}
                  </span>
                </div>
                {toolsPopoverOpen && (
                  <div className="composer-popover" style={{ width: 292 }}>
                    <div className="muted" style={{ fontSize: 11, fontWeight: 600, padding: "4px 8px" }}>
                      SCOPE TOOL OR OPEN MULTI-WINDOW SPLIT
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
                            Search SharePoint, WayPoint, Teams &amp; GitHub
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
                        title={`Drag ${t.name} onto the workspace to open a Split window`}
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
                          <GripIcon size={13} />
                          <ToolAppIcon id={t.tool_id} size={16} />
                          <div style={{ minWidth: 0, textAlign: "left" }}>
                            <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink)" }}>
                              {TOOL_SCOPE_META[t.tool_id]?.mention || t.name}
                            </div>
                            <div className="muted" style={{ fontSize: 10.5 }}>
                              {selectedScope === t.tool_id ? "Active filter" : "Click to ask · Drag or Split"}
                            </div>
                          </div>
                        </button>
                        <button
                          type="button"
                          className="icon-btn"
                          style={{ width: 24, height: 24 }}
                          title={`Open ${t.name} in Split window`}
                          aria-label={`Open ${t.name} in Split window`}
                          onClick={(e) => {
                            e.stopPropagation();
                            setToolsPopoverOpen(false);
                            setSplitToolId(t.tool_id);
                            setFocusedPane("right");
                          }}
                        >
                          <SplitColumnsIcon size={13} />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <div className="row" style={{ gap: 8 }}>
              {voice.supported && (
                <MicButton listening={voice.listening} disabled={loading} onStart={() => void voice.start()} onStop={voice.stop} />
              )}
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

      {/* Visual Drop Overlay when dragging a tool or chat from anywhere over Assistant */}
      {!splitToolId && isDragOverLayout && (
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
          <ToolAppIcon id={draggingToolId || "all"} size={28} />
          <div style={{ fontSize: 14, fontWeight: 700, color: "var(--ink)" }}>
            Drop {draggingToolId ? TOOL_SCOPE_META[draggingToolId]?.label || draggingToolId : "tool or chat"} here
          </div>
          <div className="muted" style={{ fontSize: 12 }}>
            Opens side-by-side Split view right beside your Assistant conversation
          </div>
        </div>
      )}

      {/* Draggable Vertical Resizer Divider */}
      {splitToolId && !splitMaximized && (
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

      {/* Adaptive Right Split View Pane (Claude Duet / ChatGPT Dots Workspace Split) */}
      {splitToolId && (
        <aside
          className={`multi-view-panel ${focusedPane === "right" ? "pane-focused" : ""}`}
          aria-label="Split View Workspace"
          onMouseDown={() => setFocusedPane("right")}
        >
          {/* Primary Split Pane (Pane 1) */}
          <div
            className={`multi-view-pane-block ${dropTargetZone === "pane1" ? "drop-active" : ""}`}
            onDragOver={(e) => {
              if (isWorkspaceDragEvent(e)) {
                e.preventDefault();
                setDropTargetZone("pane1");
              }
            }}
            onDragLeave={() => dropTargetZone === "pane1" && setDropTargetZone(null)}
            onDrop={(e) => handleWorkspaceDrop(e, "pane1")}
          >
            <div className="between" style={{ padding: "8px 12px", borderBottom: "1px solid var(--line)", gap: 6, flexShrink: 0, flexWrap: "wrap" }}>
              <div className="row" style={{ gap: 7, minWidth: 0 }}>
                {splitToolId === "chat" ? <SplitChatIcon size={15} /> : <ToolAppIcon id={splitToolId} size={15} />}
                <span style={{ fontSize: 12.5, fontWeight: 700 }}>
                  {splitToolId === "chat"
                    ? splitSessionObj?.title || "2nd Split Chat"
                    : TOOL_SCOPE_META[splitToolId]?.label || splitToolId}
                </span>
              </div>

              <div className="row" style={{ gap: 4, position: "relative" }} ref={splitDotsRef}>
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="Split view options"
                  title="Split view options"
                  onClick={() => setSplitDotsOpen((o) => !o)}
                >
                  <MoreDotsIcon size={15} />
                </button>
                {splitDotsOpen && (
                  <div className="split-dots-menu">
                    <button
                      type="button"
                      className="menu-item"
                      onClick={() => {
                        setSplitDotsOpen(false);
                        setSplitSecondToolId(null);
                        onSplitSessionChange?.(null);
                        setSplitDraftMsgs([]);
                        setSplitToolId("chat");
                      }}
                    >
                      <span className="row" style={{ gap: 7 }}>
                        <SplitChatIcon size={14} />
                        <span>New 2nd Chat in Split</span>
                      </span>
                    </button>
                    {splitToolId !== "chat" && (
                      <button
                        type="button"
                        className="menu-item"
                        onClick={() => {
                          setSplitDotsOpen(false);
                          if (splitSecondToolId) {
                            setSplitSecondToolId(null);
                          } else {
                            const nextSecond =
                              coreTools.find((t) => t.tool_id !== splitToolId)?.tool_id || "waypoint";
                            setSplitSecondToolId(nextSecond);
                          }
                        }}
                      >
                        <span className="row" style={{ gap: 7 }}>
                          <SplitColumnsIcon size={14} />
                          <span>{splitSecondToolId ? "Hide 2nd Tool Pane" : "Stack 2nd Tool Below"}</span>
                        </span>
                      </button>
                    )}
                    <button
                      type="button"
                      className="menu-item"
                      onClick={() => {
                        setSplitDotsOpen(false);
                        setSplitReversed((r) => !r);
                      }}
                    >
                      <span className="row" style={{ gap: 7 }}>
                        <SwapIcon size={14} />
                        <span>Swap Panes (Left / Right)</span>
                      </span>
                    </button>
                    <button
                      type="button"
                      className="menu-item"
                      onClick={() => {
                        setSplitDotsOpen(false);
                        setSplitMaximized((m) => !m);
                      }}
                    >
                      <span className="row" style={{ gap: 7 }}>
                        {splitMaximized ? <MinimizeIcon size={14} /> : <MaximizeIcon size={14} />}
                        <span>{splitMaximized ? "Minimize to Split View" : "Maximize Window"}</span>
                      </span>
                    </button>
                  </div>
                )}

                {splitMaximized && (
                  <button
                    type="button"
                    className="icon-btn"
                    aria-label="Minimize to Split View"
                    title="Minimize to Split View"
                    onClick={() => setSplitMaximized(false)}
                  >
                    <MinimizeIcon size={14} />
                  </button>
                )}

                <button
                  type="button"
                  className="icon-btn"
                  aria-label="Close split window"
                  title="Close split window"
                  onClick={() => {
                    if (splitSecondToolId) {
                      setSplitToolId(splitSecondToolId);
                      setSplitSecondToolId(null);
                    } else {
                      setSplitToolId(null);
                      setSplitMaximized(false);
                      onSplitSessionChange?.(null);
                    }
                  }}
                >
                  <CloseIcon size={14} />
                </button>
              </div>
            </div>

            {/* Window 2 Scrollable Workspace + Independent Conversation */}
            <div className="claude-scroll" style={{ padding: "12px 14px 8px" }}>
              <div className="claude-inner" style={{ gap: 12 }}>
                {splitToolId !== "chat" && (
                  <details className="claude-trace" open>
                    <summary className="muted" style={{ cursor: "pointer", fontSize: 12, fontWeight: 700 }}>
                      Live {TOOL_SCOPE_META[splitToolId]?.label || splitToolId} records
                    </summary>
                    <div style={{ marginTop: 8, display: "grid", gap: 10 }}>
                      {renderToolWorkspaceBody(splitToolId)}
                    </div>
                  </details>
                )}

                {splitChatMessages.length === 0 ? (
                  <div className="muted" style={{ fontSize: 12.5, padding: "10px 4px", textAlign: "center" }}>
                    {splitToolId === "chat"
                      ? "Start an independent 2nd chat here (separate from Window 1)."
                      : `Ask ${TOOL_SCOPE_META[splitToolId]?.label || splitToolId} questions here — runs independently in this window only.`}
                  </div>
                ) : (
                  splitChatMessages.map((m, mi) =>
                    m.who === "me" ? (
                      <div key={mi} className="user-turn-shell">
                        <div className="user-turn-bubble-wrap">
                          <div className="msg-turn-user claude-self">
                            {m.attachments && m.attachments.length > 0 && (
                              <div className="row" style={{ marginBottom: 6 }}>
                                {m.attachments.map((att, ai) =>
                                  att.previewUrl ? (
                                    <img
                                      key={ai}
                                      src={att.previewUrl}
                                      alt={att.name}
                                      style={{ maxWidth: 140, maxHeight: 90, borderRadius: 8, border: "1px solid var(--line)" }}
                                    />
                                  ) : (
                                    <span key={ai} className="badge">{att.name}</span>
                                  )
                                )}
                              </div>
                            )}
                            <div className="turn-body-text" style={{ paddingLeft: 0 }}>{m.text}</div>
                          </div>
                        </div>
                      </div>
                    ) : (
                      <div key={mi} className="msg-turn-assistant">
                        <div className="turn-header">
                          <ToolAppIcon id="ai" size={20} />
                          <span className="turn-name">Cosmo Assistant</span>
                        </div>
                        <div className="turn-assistant-body">
                          {m.res && renderBotAnswerBody(m.res)}
                        </div>
                      </div>
                    )
                  )
                )}

                {splitChatLoading && (
                  <div className="msg-assistant muted" style={{ fontSize: 13 }}>
                    Checking authorized sources...
                  </div>
                )}

                {splitError && (
                  <div className="badge bad" style={{ padding: "8px 10px" }}>
                    {splitError}
                  </div>
                )}

                <div ref={splitBottomRef} />
              </div>
            </div>

            {/* Identical Composer Box in Window 2 (Independent from Window 1) */}
            <div className="claude-composer-dock">
              <div className="claude-composer-box">
                <input
                  ref={splitFileInputRef}
                  type="file"
                  multiple
                  accept="image/*,.pdf,.docx,.doc,.xlsx,.xls,.step,.stp,.csv,.txt,.json,.yaml,.yml,.md"
                  style={{ display: "none" }}
                  onChange={(e) => {
                    handleFilesPicked(e.target.files, true);
                    e.target.value = "";
                  }}
                />

                {splitAttachments.length > 0 && (
                  <div className="composer-attachments">
                    {splitAttachments.map((att, i) => (
                      <div key={`${att.name}-${i}`} className="att-chip">
                        {att.previewUrl ? (
                          <img src={att.previewUrl} alt={att.name} className="att-thumb" />
                        ) : (
                          <span className="mono" style={{ fontSize: 11, fontWeight: 700 }}>FILE</span>
                        )}
                        <span style={{ maxWidth: 140, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {att.name}
                        </span>
                        <button
                          type="button"
                          className="icon-btn"
                          style={{ width: 20, height: 20 }}
                          onClick={() => setSplitAttachments((prev) => prev.filter((_, idx) => idx !== i))}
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
                    ref={splitInputRef}
                    rows={1}
                    className="claude-input"
                    placeholder={
                      splitToolId === "chat"
                        ? "Ask Cosmo Assistant in this window…"
                        : `Ask directly inside ${TOOL_SCOPE_META[splitToolId]?.label || splitToolId} or paste text...`
                    }
                    value={splitMiniInput}
                    onChange={(e) => setSplitMiniInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        submitSplitMiniPrompt();
                      }
                    }}
                  />
                </div>

                <div className="composer-toolbar">
                  <div className="composer-left-tools">
                    <button
                      type="button"
                      className="composer-tool-btn"
                      onClick={() => splitFileInputRef.current?.click()}
                      aria-label="Upload files or images"
                      title="Upload files or images"
                    >
                      <PlusIcon size={15} />
                    </button>
                    <span className="composer-tools-pill" style={{ cursor: "default" }}>
                      {splitToolId === "chat" ? (
                        <SplitChatIcon size={13} />
                      ) : (
                        <ToolAppIcon id={splitToolId} size={13} />
                      )}
                      <span>
                        {splitToolId === "chat"
                          ? "2nd Chat"
                          : TOOL_SCOPE_META[splitToolId]?.mention || splitToolId}
                      </span>
                    </span>
                  </div>

                  <div className="row" style={{ gap: 8 }}>
                    <button
                      type="button"
                      className="send-circle-btn"
                      disabled={splitChatLoading || (!splitMiniInput.trim() && splitAttachments.length === 0)}
                      onClick={submitSplitMiniPrompt}
                      aria-label="Send in split window"
                      title="Send in split window"
                    >
                      <ArrowUpIcon size={16} />
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Optional Parallel 2nd Tool Pane (Pane 2) */}
          {splitToolId !== "chat" && (splitSecondToolId ? (
            <div
              className={`multi-view-pane-block ${dropTargetZone === "pane2" ? "drop-active" : ""}`}
              style={{ borderBottom: 0 }}
              onDragOver={(e) => {
                if (isWorkspaceDragEvent(e)) {
                  e.preventDefault();
                  setDropTargetZone("pane2");
                }
              }}
              onDragLeave={() => dropTargetZone === "pane2" && setDropTargetZone(null)}
              onDrop={(e) => handleWorkspaceDrop(e, "pane2")}
            >
              <div className="between" style={{ padding: "8px 12px", borderBottom: "1px solid var(--line)", gap: 6, flexShrink: 0, flexWrap: "wrap" }}>
                <div className="row" style={{ gap: 7, minWidth: 0 }}>
                  <ToolAppIcon id={splitSecondToolId} size={15} />
                  <span style={{ fontSize: 12.5, fontWeight: 700 }}>
                    {TOOL_SCOPE_META[splitSecondToolId]?.label || splitSecondToolId}
                  </span>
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
          ) : isDragOverLayout ? (
            <div
              className={`multi-view-drop-footer ${dropTargetZone === "pane2" ? "over" : ""}`}
              onDragOver={(e) => {
                if (isWorkspaceDragEvent(e)) {
                  e.preventDefault();
                  setDropTargetZone("pane2");
                }
              }}
              onDragLeave={() => dropTargetZone === "pane2" && setDropTargetZone(null)}
              onDrop={(e) => handleWorkspaceDrop(e, "pane2")}
            >
              <span className="muted" style={{ fontSize: 11.5 }}>
                Drop here to open a 2nd split window for this tool
              </span>
            </div>
          ) : null)}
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
      {studioArt && (
        <StudioPane userId={actor.user_id} artifact={studioArt} onChange={setStudioArt} onClose={() => setStudioArt(null)} />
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
