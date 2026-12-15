"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";
import type {
  ApprovalDoc,
  CalendarMeeting,
  ChatMessage,
  ChatSession,
  GitIssue,
  MergeRequest,
  MorningBrief,
  RegisterRow,
  RepoData,
  RoleUser,
  TeamsCard,
  TeamsMessage,
  ToolConnection,
  ToolHistoryItem,
  TrackedParameter,
  ProductTreeNode,
  WaypointAllocations,
  WaypointCR,
  WaypointInterface,
  WaypointMilestone,
  WaypointProject,
  WaypointRequirement,
} from "@/lib/types";
import {
  CameraIcon,
  BellIcon,
  ChatIcon,
  CheckIcon,
  CloseIcon,
  MoonIcon,
  MoreDotsIcon,
  PinIcon,
  PlusIcon,
  SettingsIcon,
  SidebarToggleIcon,
  SunIcon,
  ToolAppIcon,
  ToolsGridIcon,
  TrashIcon,
} from "./AppIcons";
import { AskAndPlanConsole } from "./AskAndPlanConsole";
import { ConnectedAppsView } from "./ConnectedAppsView";
import { SignInPage } from "./SignInPage";

function roleInitials(nameOrRole: string): string {
  const words = nameOrRole.replace(/[^A-Za-z0-9 ]+/g, " ").trim().split(/\s+/);
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  return nameOrRole.slice(0, 2).toUpperCase();
}

const HISTORY_BUCKETS = [
  "Last 1 hour",
  "Today",
  "Yesterday",
  "Last 7 days",
  "Last 30 days",
  "Older",
] as const;

type HistoryBucket = (typeof HISTORY_BUCKETS)[number];

function chatTimeBucket(ts?: string): HistoryBucket {
  if (!ts) return "Last 1 hour";
  const normalized = ts.includes("T") ? ts : ts.replace(" ", "T");
  const d = new Date(normalized);
  if (Number.isNaN(d.getTime())) return "Today";
  const now = new Date();
  const diffMs = now.getTime() - d.getTime();
  if (diffMs <= 3_600_000) return "Last 1 hour";
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startYesterday = startToday - 86_400_000;
  const startWeek = startToday - 7 * 86_400_000;
  const startMonth = startToday - 30 * 86_400_000;
  const t = d.getTime();
  if (t >= startToday) return "Today";
  if (t >= startYesterday) return "Yesterday";
  if (t >= startWeek) return "Last 7 days";
  if (t >= startMonth) return "Last 30 days";
  return "Older";
}

function resizeProfileImage(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const img = new Image();
      img.onload = () => {
        const size = 144;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        if (!ctx) {
          resolve(String(reader.result || ""));
          return;
        }
        const minSide = Math.min(img.width, img.height);
        const sx = (img.width - minSide) / 2;
        const sy = (img.height - minSide) / 2;
        ctx.drawImage(img, sx, sy, minSide, minSide, 0, 0, size, size);
        resolve(canvas.toDataURL("image/jpeg", 0.85));
      };
      img.onerror = () => resolve(String(reader.result || ""));
      img.src = String(reader.result || "");
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

export function MissionControlApp() {
  const [sessionUser, setSessionUser] = useState<RoleUser | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [tab, setTab] = useState<"ask" | "tools">("ask");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<"profile" | "appearance" | "history">("profile");

  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [dataMode, setDataMode] = useState<string>("Local model – internal data");
  const [profileAvatar, setProfileAvatar] = useState<string | null>(null);
  const [nameInput, setNameInput] = useState("");
  const [emailInput, setEmailInput] = useState("");
  const [currentPw, setCurrentPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [showCurrentPw, setShowCurrentPw] = useState(false);
  const [showNewPw, setShowNewPw] = useState(false);
  const [profileBusy, setProfileBusy] = useState(false);
  const [profileMsg, setProfileMsg] = useState("");
  const [profileErr, setProfileErr] = useState("");

  const [clearRange, setClearRange] = useState<"1h" | "7d" | "30d" | "all">("all");
  const [confirmClearChats, setConfirmClearChats] = useState(false);
  const [clearHistoryMsg, setClearHistoryMsg] = useState("");
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [notifFilter, setNotifFilter] = useState<"all" | "assigned" | "auto">("all");
  const [notifRefreshing, setNotifRefreshing] = useState(false);
  const [eventsFeed, setEventsFeed] = useState<{ time: string; channel: string; text: string }[]>([]);

  const accountRef = useRef<HTMLDivElement | null>(null);
  const avatarInputRef = useRef<HTMLInputElement | null>(null);

  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const activeSessionIdRef = useRef<string | null>(null);
  const [draftMessages, setDraftMessages] = useState<ChatMessage[]>([]);
  const [menuSessionId, setMenuSessionId] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null);
  const [externalScope, setExternalScope] = useState<string | null>(null);
  const [splitSessionId, setSplitSessionId] = useState<string | null>(null);

  const [tools, setTools] = useState<ToolConnection[]>([]);
  const [selectedTool, setSelectedTool] = useState<string>("m365");
  const [toolViewMode, setToolViewMode] = useState<"hub" | "app">("hub");
  const [briefing, setBriefing] = useState<MorningBrief | null>(null);
  const [meetings, setMeetings] = useState<CalendarMeeting[]>([]);
  const [milestones, setMilestones] = useState<WaypointMilestone[]>([]);
  const [waypointProjects, setWaypointProjects] = useState<WaypointProject[]>([]);
  const [productTree, setProductTree] = useState<ProductTreeNode[]>([]);
  const [waypointReqs, setWaypointReqs] = useState<WaypointRequirement[]>([]);
  const [waypointInterfaces, setWaypointInterfaces] = useState<WaypointInterface[]>([]);
  const [waypointAllocations, setWaypointAllocations] = useState<WaypointAllocations | null>(null);
  const [crs, setCrs] = useState<WaypointCR[]>([]);
  const [docs, setDocs] = useState<ApprovalDoc[]>([]);
  const [parameters, setParameters] = useState<TrackedParameter[]>([]);
  const [teamsCards, setTeamsCards] = useState<TeamsCard[]>([]);
  const [teamsMessages, setTeamsMessages] = useState<TeamsMessage[]>([]);
  const [registerRows, setRegisterRows] = useState<RegisterRow[]>([]);
  const [mrs, setMrs] = useState<MergeRequest[]>([]);
  const [issues, setIssues] = useState<GitIssue[]>([]);
  const [repoData, setRepoData] = useState<RepoData>({ files: {}, codeowners: [] });
  const [toolHistory, setToolHistory] = useState<ToolHistoryItem[]>([]);

  const selectSession = (sid: string | null) => {
    activeSessionIdRef.current = sid;
    setActiveSessionId(sid);
  };

  function hydrateProfileForm(u: RoleUser) {
    setNameInput(u.name || u.role);
    setEmailInput(u.email || "");
    setCurrentPw("");
    setNewPw("");
    setProfileMsg("");
    setProfileErr("");
    try {
      const savedImg = localStorage.getItem(`cosmo-avatar-${u.user_id}`);
      setProfileAvatar(savedImg || null);
    } catch {
      setProfileAvatar(null);
    }
  }

  useEffect(() => {
    const savedTheme = localStorage.getItem("cosmo-theme");
    const nextTheme: "light" | "dark" = savedTheme === "dark" ? "dark" : "light";
    setTheme(nextTheme);
    document.documentElement.setAttribute("data-theme", nextTheme);

    if (window.innerWidth <= 768) {
      setSidebarCollapsed(true);
    }

    const savedToken = localStorage.getItem("cosmo-token");
    const savedUserRaw = localStorage.getItem("cosmo-user");
    if (savedToken && savedUserRaw) {
      let parsedUser: RoleUser | null = null;
      try {
        parsedUser = JSON.parse(savedUserRaw) as RoleUser;
      } catch {
        parsedUser = null;
      }
      if (parsedUser) {
        hydrateProfileForm(parsedUser);
        const savedSid = localStorage.getItem(`cosmo-chat-sid-${parsedUser.user_id}`);
        if (savedSid) {
          activeSessionIdRef.current = savedSid;
          setActiveSessionId(savedSid);
        }
        const savedTab = localStorage.getItem(`cosmo-tab-${parsedUser.user_id}`);
        if (savedTab === "tools" || savedTab === "ask") {
          setTab(savedTab);
        }
      }
      apiGet<{ valid: boolean }>(`/api/auth/verify?token=${encodeURIComponent(savedToken)}`)
        .then((res) => {
          if (res.valid && parsedUser) {
            setSessionUser(parsedUser);
          } else {
            localStorage.removeItem("cosmo-token");
            localStorage.removeItem("cosmo-user");
          }
        })
        .catch(() => {
          if (parsedUser) setSessionUser(parsedUser);
        })
        .finally(() => setAuthChecked(true));
    } else {
      setAuthChecked(true);
    }
  }, []);

  function applyTheme(next: "light" | "dark") {
    setTheme(next);
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("cosmo-theme", next);
  }

  useEffect(() => {
    if (!sessionUser || !authChecked) return;
    localStorage.setItem(`cosmo-tab-${sessionUser.user_id}`, tab);
    if (activeSessionId) {
      localStorage.setItem(`cosmo-chat-sid-${sessionUser.user_id}`, activeSessionId);
    } else {
      localStorage.removeItem(`cosmo-chat-sid-${sessionUser.user_id}`);
    }
  }, [sessionUser, authChecked, activeSessionId, tab]);

  useEffect(() => {
    function handleOutside(e: MouseEvent) {
      if (accountRef.current && !accountRef.current.contains(e.target as Node)) {
        setAccountOpen(false);
      }
      const targetEl = e.target as HTMLElement | null;
      if (targetEl && !targetEl.closest(".chat-popover") && !targetEl.closest(".chat-more-btn")) {
        setMenuSessionId(null);
      }
    }
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, []);

  const refresh = useCallback(async (uid: string) => {
    const [
      chatList,
      toolList,
      briefRes,
      wpRes,
      apRes,
      paramRes,
      teamsRes,
      regRes,
      mrRes,
      issueRes,
      eventsRes,
      teamsMsgRes,
      repoRes,
      historyRes,
    ] = await Promise.all([
      apiGet<ChatSession[]>("/api/chats", uid),
      apiGet<ToolConnection[]>("/api/tools", uid),
      apiGet<MorningBrief>("/api/briefing", uid),
      apiGet<{
        projects?: WaypointProject[];
        product_tree?: ProductTreeNode[];
        requirements?: WaypointRequirement[];
        interfaces?: WaypointInterface[];
        milestones: WaypointMilestone[];
        change_requests: WaypointCR[];
        allocations?: WaypointAllocations;
      }>("/api/waypoint", uid),
      apiGet<ApprovalDoc[]>("/api/approvals", uid),
      apiGet<TrackedParameter[]>("/api/parameters", uid),
      apiGet<TeamsCard[]>("/api/teams", uid),
      apiGet<RegisterRow[]>("/api/register", uid),
      apiGet<MergeRequest[]>("/api/mrs", uid),
      apiGet<GitIssue[]>("/api/issues", uid),
      apiGet<{ time: string; channel: string; text: string }[]>("/api/events", uid).catch(() => []),
      apiGet<TeamsMessage[]>("/api/teams/messages", uid).catch(() => []),
      apiGet<RepoData>("/api/repo", uid).catch(() => ({ files: {}, codeowners: [] })),
      apiGet<ToolHistoryItem[]>("/api/tool/history", uid).catch(() => []),
    ]);
    setSessions(chatList);
    if (activeSessionIdRef.current && !chatList.some((c) => c.session_id === activeSessionIdRef.current)) {
      selectSession(null);
    }
    setTools(toolList);
    setBriefing(briefRes);
    setMeetings(briefRes.meetings || []);
    setMilestones(wpRes.milestones || []);
    setWaypointProjects(wpRes.projects || []);
    setProductTree(wpRes.product_tree || []);
    setWaypointReqs(wpRes.requirements || []);
    setWaypointInterfaces(wpRes.interfaces || []);
    setWaypointAllocations(wpRes.allocations || null);
    setCrs(wpRes.change_requests || []);
    setDocs(apRes);
    setParameters(paramRes);
    setTeamsCards(teamsRes);
    setTeamsMessages(teamsMsgRes || []);
    setRegisterRows(regRes);
    setMrs(mrRes);
    setIssues(issueRes);
    setRepoData(repoRes || { files: {}, codeowners: [] });
    setToolHistory(historyRes || []);
    setEventsFeed((eventsRes || []).slice(0, 8));
  }, []);

  useEffect(() => {
    if (sessionUser) {
      refresh(sessionUser.user_id);
    }
  }, [sessionUser, refresh]);

  function handleSignedIn(user: RoleUser, token: string) {
    localStorage.setItem("cosmo-token", token);
    localStorage.setItem("cosmo-user", JSON.stringify(user));
    hydrateProfileForm(user);
    setSessionUser(user);
    setTab("ask");
    selectSession(null);
    setDraftMessages([]);
  }

  function handleSignOut() {
    localStorage.removeItem("cosmo-token");
    localStorage.removeItem("cosmo-user");
    setAccountOpen(false);
    setSettingsOpen(false);
    setSessionUser(null);
  }

  async function handleAvatarUpload(files: FileList | null) {
    if (!files || !files[0] || !sessionUser) return;
    const url = await resizeProfileImage(files[0]);
    setProfileAvatar(url);
    try {
      localStorage.setItem(`cosmo-avatar-${sessionUser.user_id}`, url);
    } catch {
      // Best-effort storage
    }
  }

  function handleRemoveAvatar() {
    if (!sessionUser) return;
    setProfileAvatar(null);
    try {
      localStorage.removeItem(`cosmo-avatar-${sessionUser.user_id}`);
    } catch {
    }
  }

  async function handleSaveAccountSettings(e: React.FormEvent) {
    e.preventDefault();
    if (!sessionUser || profileBusy) return;
    setProfileBusy(true);
    setProfileMsg("");
    setProfileErr("");
    try {
      const res = await apiPost<{ ok: boolean; token: string; user: RoleUser }>("/api/auth/update_profile", {
        user: sessionUser.user_id,
        display_name: nameInput.trim(),
        email: emailInput.trim(),
        current_password: currentPw || undefined,
        new_password: newPw || undefined,
      });
      localStorage.setItem("cosmo-token", res.token);
      localStorage.setItem("cosmo-user", JSON.stringify(res.user));
      setSessionUser(res.user);
      setNameInput(res.user.name);
      setEmailInput(res.user.email || "");
      setCurrentPw("");
      setNewPw("");
      setProfileMsg("Account settings saved.");
      await refresh(res.user.user_id);
    } catch (err) {
      setProfileErr(err instanceof Error ? err.message : "Could not update profile.");
    } finally {
      setProfileBusy(false);
    }
  }

  async function handleToggleConnectTool(toolId: string, nextConnected: boolean) {
    if (!sessionUser) return;
    await apiPost(nextConnected ? "/api/tools/connect" : "/api/tools/disconnect", {
      user: sessionUser.user_id,
      tool_id: toolId,
    });
    await refresh(sessionUser.user_id);
  }

  function handleOpenToolWorkspace(toolId: string) {
    setSelectedTool(toolId);
    setToolViewMode("app");
    setTab("tools");
    if (window.innerWidth <= 768) setSidebarCollapsed(true);
  }

  function handleAskToolInChat(toolId: string, prompt?: string) {
    setExternalScope(toolId);
    if (prompt) setPendingPrompt(prompt);
    setTab("ask");
    if (window.innerWidth <= 768) setSidebarCollapsed(true);
  }

  async function handleMessagesChange(nextMsgs: ChatMessage[], firstTitle?: string) {
    if (!sessionUser) return;
    const currentId = activeSessionIdRef.current;
    if (!currentId) {
      setDraftMessages(nextMsgs);
      const created = await apiPost<ChatSession>("/api/chats/create", {
        user: sessionUser.user_id,
        title: firstTitle || "New chat",
        messages: nextMsgs,
      });
      selectSession(created.session_id);
      setSessions((prev) => [created, ...prev]);
      return;
    }
    setSessions((prev) =>
      prev.map((s) => (s.session_id === currentId ? { ...s, messages: nextMsgs } : s))
    );
    try {
      const updated = await apiPost<ChatSession>("/api/chats/update", {
        user: sessionUser.user_id,
        session_id: currentId,
        messages: nextMsgs,
      });
      setSessions((prev) => prev.map((s) => (s.session_id === updated.session_id ? updated : s)));
    } catch {
      const created = await apiPost<ChatSession>("/api/chats/create", {
        user: sessionUser.user_id,
        title: firstTitle || (nextMsgs[0]?.text || "New chat").slice(0, 48),
        messages: nextMsgs,
      });
      selectSession(created.session_id);
      setSessions((prev) => [created, ...prev.filter((s) => s.session_id !== currentId)]);
    }
  }

  async function togglePinChat(s: ChatSession) {
    if (!sessionUser) return;
    const nextPinned = !s.pinned;
    setMenuSessionId(null);
    setSessions((prev) => {
      const next = prev.map((x) => (x.session_id === s.session_id ? { ...x, pinned: nextPinned } : x));
      return next.sort((a, b) => Number(b.pinned) - Number(a.pinned));
    });
    try {
      const updated = await apiPost<ChatSession>("/api/chats/update", {
        user: sessionUser.user_id,
        session_id: s.session_id,
        pinned: nextPinned,
      });
      setSessions((prev) => {
        const next = prev.map((x) => (x.session_id === updated.session_id ? updated : x));
        return next.sort((a, b) => Number(b.pinned) - Number(a.pinned));
      });
    } catch {
      await refresh(sessionUser.user_id);
    }
  }

  async function saveRename(s: ChatSession) {
    if (!sessionUser) return;
    const clean = renameText.trim();
    if (clean) {
      const updated = await apiPost<ChatSession>("/api/chats/update", {
        user: sessionUser.user_id,
        session_id: s.session_id,
        title: clean,
      });
      setSessions((prev) => prev.map((x) => (x.session_id === updated.session_id ? updated : x)));
    }
    setRenamingId(null);
    setMenuSessionId(null);
  }

  async function removeChat(s: ChatSession) {
    if (!sessionUser) return;
    await apiPost("/api/chats/delete", { user: sessionUser.user_id, session_id: s.session_id });
    setSessions((prev) => prev.filter((x) => x.session_id !== s.session_id));
    if (activeSessionId === s.session_id) {
      selectSession(null);
      setDraftMessages([]);
    }
    setMenuSessionId(null);
  }

  async function clearChatsByRange() {
    if (!sessionUser) return;
    const res = await apiPost<{ ok: boolean; deleted?: number }>("/api/chats/clear", {
      user: sessionUser.user_id,
      range: clearRange,
    });
    const nextList = await apiGet<ChatSession[]>("/api/chats", sessionUser.user_id);
    setSessions(nextList);
    if (!nextList.some((x) => x.session_id === activeSessionId)) {
      selectSession(null);
      setDraftMessages([]);
    }
    setConfirmClearChats(false);
    setClearHistoryMsg(
      typeof res.deleted === "number"
        ? `Deleted ${res.deleted} conversation${res.deleted === 1 ? "" : "s"}.`
        : "Selected chat history cleared."
    );
  }

  if (!authChecked) {
    return (
      <div className="signin-wrap" style={{ alignItems: "center", justifyContent: "center" }}>
        <div className="card">Loading Cosmo Assistant...</div>
      </div>
    );
  }

  if (!sessionUser) {
    return <SignInPage onSignedIn={handleSignedIn} />;
  }

  const actor = sessionUser;
  const effectiveName = actor.name || actor.role;
  const activeChat = sessions.find((s) => s.session_id === activeSessionId);
  const currentMessages = activeChat ? activeChat.messages : draftMessages;
  const pinnedChats = sessions.filter((s) => s.pinned);
  const recentChats = sessions.filter((s) => !s.pinned);
  const coreToolsConnected = tools.filter((t) => t.builtin !== false && t.connected).length;

  type NotificationEntry = {
    id: string;
    category: "assigned" | "auto";
    toolId: string;
    badge: string;
    tone: "ok" | "warn" | "neutral";
    title: string;
    detail: string;
    time: string;
    prompt: string;
  };

  const notificationsList: NotificationEntry[] = [
    ...(briefing?.action_items || []).map((it) => ({
      id: `act-${it.id}`,
      category: "assigned" as const,
      toolId: it.tool_id,
      badge: "Assigned Review",
      tone: (it.severity === "ok" ? "ok" : "warn") as "ok" | "warn",
      title: it.title,
      detail: it.detail,
      time: "Needs attention",
      prompt: it.chat_prompt || `Summarize details and review options for ${it.title}`,
    })),
    ...(waypointAllocations?.owned_nodes || []).map((n) => ({
      id: `alloc-${n.node_id}`,
      category: "assigned" as const,
      toolId: "waypoint",
      badge: `Assigned ${n.node_level}`,
      tone: "ok" as const,
      title: `${n.node_id} · ${n.name}`,
      detail: `Owned Product Tree component in WayPoint`,
      time: "Allocation",
      prompt: `Summarize requirements, linked documents, and current status for ${n.node_id} (${n.name})`,
    })),
    ...teamsCards.slice(0, 3).map((c) => ({
      id: `tm-${c.card_id}`,
      category: "assigned" as const,
      toolId: "teams",
      badge: "Teams Mention",
      tone: "neutral" as const,
      title: c.title,
      detail: c.summary,
      time: c.created_at,
      prompt: `Explain this Microsoft Teams update and required action: ${c.title} — ${c.summary}`,
    })),
    ...(briefing?.completed_tasks || []).map((tk) => ({
      id: `done-${tk.id}`,
      category: "auto" as const,
      toolId: tk.tool_id,
      badge: tk.badge,
      tone: "ok" as const,
      title: tk.title,
      detail: tk.detail,
      time: "Hourly auto-check",
      prompt: tk.chat_prompt || `Explain what was completed for "${tk.title}": ${tk.detail}`,
    })),
    ...eventsFeed.slice(0, 3).map((ev, i) => ({
      id: `ev-${i}-${ev.time}`,
      category: "auto" as const,
      toolId: ev.channel === "teams" ? "teams" : ev.channel === "waypoint" ? "waypoint" : ev.channel === "gitlab" ? "gitlab" : "ai",
      badge: ev.channel.toUpperCase(),
      tone: "neutral" as const,
      title: ev.text,
      detail: "Live system event across connected workspace",
      time: ev.time,
      prompt: `Summarize recent activity and impact for: ${ev.text}`,
    })),
  ];

  const assignedNotifsCount = notificationsList.filter((n) => n.category === "assigned").length;
  const visibleNotifications =
    notifFilter === "all"
      ? notificationsList
      : notificationsList.filter((n) => n.category === notifFilter);

  function openNotificationInChat(n: NotificationEntry) {
    setNotificationsOpen(false);
    selectSession(null);
    setDraftMessages([]);
    setPendingPrompt(n.prompt);
    setTab("ask");
  }

  async function triggerHourlyRefresh() {
    setNotifRefreshing(true);
    try {
      await apiPost("/api/critic/trigger", {
        user: actor.user_id,
        trigger_type: "cad_upload",
        artifact: "Housing_v4.step",
      });
      await refresh(actor.user_id);
    } finally {
      setNotifRefreshing(false);
    }
  }

  const renderChatRow = (s: ChatSession) => {
    const isActive = tab === "ask" && activeSessionId === s.session_id;
    const menuOpen = menuSessionId === s.session_id;
    return (
      <div key={s.session_id} className={`chat-row ${isActive ? "active" : ""} ${menuOpen ? "menu-open" : ""}`}>
        {renamingId === s.session_id ? (
          <input
            className="input"
            style={{ height: 28, fontSize: 12, padding: "2px 6px" }}
            value={renameText}
            autoFocus
            onChange={(e) => setRenameText(e.target.value)}
            onBlur={() => saveRename(s)}
            onKeyDown={(e) => {
              if (e.key === "Enter") saveRename(s);
              if (e.key === "Escape") setRenamingId(null);
            }}
          />
        ) : (
          <>
            <button
              className="chat-row-btn"
              draggable
              onDragStart={(e) => {
                e.dataTransfer.setData("text/cosmo-session", s.session_id);
                e.dataTransfer.setData("text/plain", s.session_id);
                e.dataTransfer.effectAllowed = "copyMove";
              }}
              onClick={(e) => {
                if (e.altKey) {
                  setSplitSessionId(s.session_id);
                  setTab("ask");
                  setMenuSessionId(null);
                  return;
                }
                selectSession(s.session_id);
                setTab("ask");
                setMenuSessionId(null);
                if (window.innerWidth <= 768) setSidebarCollapsed(true);
              }}
              title={`${s.title} · Drag or Alt+Click to open in Split View`}
            >
              <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{s.title}</span>
            </button>
            <button
              type="button"
              className={`chat-pin-btn ${s.pinned ? "pinned" : ""}`}
              aria-label={s.pinned ? "Unpin chat" : "Pin chat"}
              title={s.pinned ? "Unpin chat" : "Pin chat"}
              onClick={(e) => {
                e.stopPropagation();
                togglePinChat(s);
              }}
            >
              <PinIcon size={12} />
            </button>
            <button
              type="button"
              className="chat-more-btn"
              aria-label="Chat options"
              onClick={(e) => {
                e.stopPropagation();
                setMenuSessionId(menuOpen ? null : s.session_id);
              }}
            >
              <MoreDotsIcon size={14} />
            </button>
            {menuOpen && (
              <div className="chat-popover" onClick={(e) => e.stopPropagation()}>
                <button
                  type="button"
                  className="menu-item"
                  onClick={() => {
                    setRenamingId(s.session_id);
                    setRenameText(s.title);
                    setMenuSessionId(null);
                  }}
                >
                  Rename
                </button>
                <button
                  type="button"
                  className="menu-item"
                  onClick={() => {
                    setSplitSessionId(s.session_id);
                    setTab("ask");
                    setMenuSessionId(null);
                    if (window.innerWidth <= 768) setSidebarCollapsed(true);
                  }}
                >
                  Open in Split View
                </button>
                <button
                  type="button"
                  className="menu-item"
                  onClick={() => togglePinChat(s)}
                >
                  {s.pinned ? "Unpin" : "Pin"}
                </button>
                <button
                  type="button"
                  className="menu-item danger"
                  onClick={() => removeChat(s)}
                >
                  Delete
                </button>
              </div>
            )}
          </>
        )}
      </div>
    );
  };

  return (
    <div className="app-shell">
      {!sidebarCollapsed && <div className="mobile-scrim" onClick={() => setSidebarCollapsed(true)} />}

      <aside className={`sidebar ${sidebarCollapsed ? "collapsed" : ""}`}>
        <div className="sidebar-head">
          {!sidebarCollapsed && <span className="sidebar-brand">Cosmo Assistant</span>}
          <button
            className="icon-btn"
            onClick={() => setSidebarCollapsed(!sidebarCollapsed)}
            title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <SidebarToggleIcon size={16} />
          </button>
        </div>

        <button
          className="sidebar-new-btn"
          title="New chat"
          onClick={() => {
            selectSession(null);
            setDraftMessages([]);
            setTab("ask");
            if (window.innerWidth <= 768) setSidebarCollapsed(true);
          }}
        >
          <PlusIcon size={15} />
          {!sidebarCollapsed && <span>New chat</span>}
        </button>

        <nav className="sidebar-nav" style={{ marginBottom: 4 }}>
          <button
            type="button"
            className={`nav-btn ${tab === "ask" ? "active" : ""}`}
            onClick={() => {
              setTab("ask");
              if (window.innerWidth <= 768) setSidebarCollapsed(true);
            }}
            title="Assistant"
          >
            <span className="nav-btn-left">
              <ChatIcon size={15} />
              {!sidebarCollapsed && <span>Assistant</span>}
            </span>
          </button>

          <button
            type="button"
            draggable
            onDragStart={(e) => {
              e.dataTransfer.setData("text/cosmo-tool", "all");
              e.dataTransfer.setData("text/plain", "all");
              e.dataTransfer.effectAllowed = "copyMove";
            }}
            className={`nav-btn ${tab === "tools" ? "active" : ""}`}
            onClick={() => {
              setTab("tools");
              setToolViewMode("hub");
              if (window.innerWidth <= 768) setSidebarCollapsed(true);
            }}
            title="Connect tools · Click to open or drag into Assistant for Split View"
          >
            <span className="nav-btn-left">
              <ToolsGridIcon size={15} />
              {!sidebarCollapsed && <span>Connect tools</span>}
            </span>
            {!sidebarCollapsed && (
              <span className="badge" style={{ fontSize: 10.5, padding: "1px 6px" }}>
                {coreToolsConnected}
              </span>
            )}
          </button>
        </nav>

        {!sidebarCollapsed && (
          <div className="chat-history-scroll">
            {pinnedChats.length > 0 && (
              <>
                <div className="chat-section-label">Pinned</div>
                {pinnedChats.map(renderChatRow)}
              </>
            )}
            {recentChats.length === 0 && pinnedChats.length === 0 ? (
              <>
                <div className="chat-section-label">Today</div>
                <div className="muted" style={{ fontSize: 12, padding: "4px 8px" }}>
                  No conversations yet
                </div>
              </>
            ) : (
              HISTORY_BUCKETS.map((bucket) => {
                const list = recentChats.filter((c) => chatTimeBucket(c.updated_at || c.created_at) === bucket);
                if (list.length === 0) return null;
                return (
                  <div key={bucket}>
                    <div className="chat-section-label">{bucket}</div>
                    {list.map(renderChatRow)}
                  </div>
                );
              })
            )}
          </div>
        )}

        {/* Signed-in User Profile Trigger at Sidebar Bottom */}
        <div className="sidebar-account" ref={accountRef}>
          {accountOpen && (
            <div className="account-menu">
              <div style={{ padding: "6px 9px", borderBottom: "1px solid var(--line)", marginBottom: 4 }}>
                <div style={{ fontSize: 12, fontWeight: 600 }}>{effectiveName}</div>
                {actor.email && (
                  <div
                    className="muted mono"
                    style={{ fontSize: 11, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}
                    title={actor.email}
                  >
                    {actor.email}
                  </div>
                )}
                <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                  Signed in with Microsoft
                </div>
              </div>
              <button
                type="button"
                className="menu-item"
                onClick={() => {
                  setAccountOpen(false);
                  hydrateProfileForm(actor);
                  setSettingsTab("profile");
                  setConfirmClearChats(false);
                  setClearHistoryMsg("");
                  setSettingsOpen(true);
                }}
              >
                <span className="row" style={{ gap: 7 }}>
                  <SettingsIcon size={14} />
                  <span>Settings</span>
                </span>
              </button>
              <button type="button" className="menu-item danger" onClick={handleSignOut}>
                <span>Sign out</span>
              </button>
            </div>
          )}

          <button
            type="button"
            className="account-trigger"
            onClick={() => setAccountOpen(!accountOpen)}
            aria-expanded={accountOpen}
            title={`${effectiveName} · Signed in with Microsoft`}
          >
            <span className="avatar-circle">
              {profileAvatar ? (
                <img src={profileAvatar} alt={effectiveName} />
              ) : (
                roleInitials(effectiveName)
              )}
            </span>
            {!sidebarCollapsed && (
              <>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 600, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                    {effectiveName}
                  </div>
                  <div className="muted" style={{ fontSize: 11, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                    Signed in with Microsoft
                  </div>
                </div>
                <MoreDotsIcon size={14} />
              </>
            )}
          </button>
        </div>
      </aside>

      <div className="content-col">
        <header className="topbar">
          <div className="row" style={{ gap: 8 }}>
            <button
              className="icon-btn mobile-drawer-btn"
              onClick={() => setSidebarCollapsed(!sidebarCollapsed)}
              aria-label="Open menu"
            >
              <SidebarToggleIcon size={16} />
            </button>
            <span style={{ fontWeight: 700, fontSize: 14.5 }}>Cosmo Assistant</span>
          </div>
          <div className="spacer" />
          <button
            type="button"
            className="notif-trigger-btn"
            aria-label="Open notifications and hourly activity"
            title="Notifications, assigned items & hourly AI performance"
            onClick={() => setNotificationsOpen(true)}
          >
            <BellIcon size={16} />
            <span className="hide-sm">Notifications</span>
            {notificationsList.length > 0 && (
              <span className="notif-count-badge">{assignedNotifsCount || notificationsList.length}</span>
            )}
          </button>
        </header>

        <main className={`main-pane ${tab === "ask" ? "claude-mode" : toolViewMode === "hub" ? "tools-hub-mode" : ""}`}>
          {tab === "ask" ? (
            <AskAndPlanConsole
              actor={actor}
              profileName={effectiveName}
              profileAvatar={profileAvatar}
              messages={currentMessages}
              sessions={sessions}
              splitSessionId={splitSessionId}
              onSplitSessionChange={(sid) => setSplitSessionId(sid)}
              tools={tools}
              briefing={briefing}
              waypointReqs={waypointReqs}
              crs={crs}
              productTree={productTree}
              waypointInterfaces={waypointInterfaces}
              docs={docs}
              registerRows={registerRows}
              meetings={meetings}
              teamsCards={teamsCards}
              teamsMessages={teamsMessages}
              mrs={mrs}
              issues={issues}
              pendingPrompt={pendingPrompt}
              externalScope={externalScope}
              onClearPendingPrompt={() => setPendingPrompt(null)}
              onClearExternalScope={() => setExternalScope(null)}
              onMessagesChange={handleMessagesChange}
              onStateChanged={() => refresh(actor.user_id)}
              onDataModeChange={setDataMode}
              onToggleConnectTool={handleToggleConnectTool}
              onOpenToolWorkspace={handleOpenToolWorkspace}
            />
          ) : (
            <ConnectedAppsView
              actor={actor}
              tools={tools}
              selectedTool={selectedTool}
              viewMode={toolViewMode}
              onSelectTool={(id) => setSelectedTool(id)}
              onViewModeChange={(mode) => setToolViewMode(mode)}
              onToggleConnect={handleToggleConnectTool}
              onAskToolInChat={handleAskToolInChat}
              meetings={meetings}
              milestones={milestones}
              waypointProjects={waypointProjects}
              productTree={productTree}
              waypointReqs={waypointReqs}
              waypointInterfaces={waypointInterfaces}
              waypointAllocations={waypointAllocations}
              crs={crs}
              docs={docs}
              parameters={parameters}
              teamsCards={teamsCards}
              teamsMessages={teamsMessages}
              registerRows={registerRows}
              mrs={mrs}
              issues={issues}
              repoData={repoData}
              toolHistory={toolHistory}
              onRefresh={() => refresh(actor.user_id)}
            />
          )}
        </main>
      </div>

      {/* Right-Side Hourly Notifications, Assignments & AI Performance Drawer */}
      {notificationsOpen && (
        <div className="notif-backdrop" onClick={() => setNotificationsOpen(false)}>
          <aside className="notif-drawer" onClick={(e) => e.stopPropagation()} aria-label="Notifications">
            <div className="between" style={{ paddingBottom: 10, borderBottom: "1px solid var(--line)" }}>
              <div className="row" style={{ gap: 8 }}>
                <BellIcon size={17} />
                <div>
                  <div style={{ fontSize: 15, fontWeight: 700 }}>Notifications &amp; Activity</div>
                  <div className="muted" style={{ fontSize: 11.5 }}>
                    Hourly checks, assigned work &amp; assistant performance
                  </div>
                </div>
              </div>
              <button
                type="button"
                className="icon-btn"
                aria-label="Close notifications"
                onClick={() => setNotificationsOpen(false)}
              >
                <CloseIcon size={16} />
              </button>
            </div>

            {/* Hourly Performance & Autonomy Summary Strip */}
            <div className="notif-perf-card">
              <div className="between" style={{ gap: 8, marginBottom: 6 }}>
                <span style={{ fontSize: 12, fontWeight: 700 }}>Assistant Performance &amp; Hourly Sync</span>
                <button
                  type="button"
                  className="filter-pill active"
                  disabled={notifRefreshing}
                  onClick={triggerHourlyRefresh}
                >
                  {notifRefreshing ? "Checking..." : "Run live check"}
                </button>
              </div>
              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                <span className="badge ok">{assignedNotifsCount} assigned</span>
                <span className="badge ok">{briefing?.active_automations ?? 0} auto workflows</span>
                <span className="badge">{coreToolsConnected} synced apps</span>
              </div>
            </div>

            {/* Filter Pills */}
            <div className="row" style={{ gap: 6 }}>
              {(
                [
                  { id: "all", label: `All (${notificationsList.length})` },
                  { id: "assigned", label: `Assigned to Me (${assignedNotifsCount})` },
                  { id: "auto", label: `Hourly & Auto (${notificationsList.length - assignedNotifsCount})` },
                ] as const
              ).map((f) => (
                <button
                  key={f.id}
                  type="button"
                  className={`filter-pill ${notifFilter === f.id ? "active" : ""}`}
                  style={{ padding: "4px 10px", fontSize: 11.5 }}
                  onClick={() => setNotifFilter(f.id)}
                >
                  {f.label}
                </button>
              ))}
            </div>

            {/* Clickable Notification Feed -> Opens directly in Chat */}
            <div className="notif-scroll">
              {visibleNotifications.length === 0 ? (
                <div className="muted" style={{ padding: 16, textAlign: "center", fontSize: 12.5 }}>
                  No notifications in this filter right now.
                </div>
              ) : (
                visibleNotifications.map((n) => (
                  <button
                    key={n.id}
                    type="button"
                    className="notif-item"
                    onClick={() => openNotificationInChat(n)}
                  >
                    <div className="between" style={{ gap: 8, width: "100%" }}>
                      <span className="row" style={{ gap: 6, minWidth: 0 }}>
                        <ToolAppIcon id={n.toolId} size={15} />
                        <span
                          style={{
                            fontSize: 12.5,
                            fontWeight: 600,
                            color: "var(--ink)",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {n.title}
                        </span>
                      </span>
                      <span className={`badge ${n.tone === "neutral" ? "" : n.tone}`} style={{ fontSize: 10, flexShrink: 0 }}>
                        {n.badge}
                      </span>
                    </div>
                    <div className="muted" style={{ fontSize: 11.5, textAlign: "left", lineHeight: 1.4 }}>
                      {n.detail}
                    </div>
                    <div className="between" style={{ width: "100%", marginTop: 2 }}>
                      <span className="muted" style={{ fontSize: 10.5 }}>{n.time}</span>
                      <span style={{ fontSize: 11, fontWeight: 600, color: "var(--accent)" }}>Open in chat →</span>
                    </div>
                  </button>
                ))
              )}
            </div>
          </aside>
        </div>
      )}

      {/* Large Centered ChatGPT / Claude-Style Settings Modal with Top Filter Tabs */}
      {settingsOpen && (
        <div className="modal-backdrop" onClick={() => setSettingsOpen(false)}>
          <div
            className="modal-card"
            style={{ width: "min(680px, 95vw)", maxWidth: 680, padding: "22px 24px" }}
            onClick={(e) => e.stopPropagation()}
          >
            {/* Header */}
            <div className="between" style={{ marginBottom: 14 }}>
              <div className="row" style={{ gap: 8 }}>
                <SettingsIcon size={17} />
                <h3 style={{ margin: 0, fontSize: 17, fontWeight: 700 }}>Settings</h3>
              </div>
              <button
                type="button"
                className="icon-btn"
                aria-label="Close settings"
                onClick={() => setSettingsOpen(false)}
              >
                <CloseIcon size={16} />
              </button>
            </div>

            {/* Top Filter Tab Buttons (Profile · Appearance · History) */}
            <div
              className="row"
              style={{
                gap: 6,
                paddingBottom: 14,
                marginBottom: 16,
                borderBottom: "1px solid var(--line)",
              }}
            >
              {(
                [
                  { id: "profile", label: "Profile & Account" },
                  { id: "appearance", label: "Appearance" },
                  { id: "history", label: "Chat History" },
                ] as const
              ).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`btn ${settingsTab === t.id ? "btn-primary" : ""}`}
                  style={{ fontSize: 12.5, padding: "6px 14px", borderRadius: 999 }}
                  onClick={() => {
                    setSettingsTab(t.id);
                    setConfirmClearChats(false);
                  }}
                >
                  {t.label}
                </button>
              ))}
            </div>

            <input
              ref={avatarInputRef}
              type="file"
              accept="image/*"
              style={{ display: "none" }}
              onChange={(e) => {
                handleAvatarUpload(e.target.files);
                e.target.value = "";
              }}
            />

            {/* TAB 1: Profile & Account (Photo + Name + Email + Password) */}
            {settingsTab === "profile" && (
              <form onSubmit={handleSaveAccountSettings} style={{ display: "grid", gap: 14 }}>
                <div
                  className="row"
                  style={{
                    gap: 16,
                    padding: "14px",
                    borderRadius: 10,
                    border: "1px solid var(--line)",
                    background: "var(--bg-subtle)",
                    alignItems: "center",
                  }}
                >
                  <span className="profile-avatar-lg" style={{ width: 64, height: 64, fontSize: 20 }}>
                    {profileAvatar ? (
                      <img src={profileAvatar} alt={effectiveName} />
                    ) : (
                      roleInitials(effectiveName)
                    )}
                  </span>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontWeight: 700, fontSize: 15 }}>{effectiveName}</div>
                    <div className="muted" style={{ fontSize: 12.5, marginTop: 2 }}>
                      {actor.role} · {actor.team_space_label}
                    </div>
                    <div className="row" style={{ gap: 8, marginTop: 8 }}>
                      <button
                        type="button"
                        className="btn"
                        style={{ fontSize: 12, padding: "4px 10px" }}
                        onClick={() => avatarInputRef.current?.click()}
                      >
                        <CameraIcon size={13} />
                        <span>Upload photo</span>
                      </button>
                      {profileAvatar && (
                        <button
                          type="button"
                          className="btn"
                          style={{ fontSize: 12, padding: "4px 10px", color: "var(--bad)" }}
                          onClick={handleRemoveAvatar}
                        >
                          <TrashIcon size={13} />
                          <span>Remove</span>
                        </button>
                      )}
                    </div>
                  </div>
                </div>

                <div className="grid-2" style={{ gap: 12 }}>
                  <div>
                    <label className="signin-label" htmlFor="prof-name">Display name</label>
                    <input
                      id="prof-name"
                      className="input"
                      value={nameInput}
                      onChange={(e) => setNameInput(e.target.value)}
                      placeholder="Your display name"
                      required
                    />
                  </div>
                  <div>
                    <label className="signin-label" htmlFor="prof-email">Work email</label>
                    <input
                      id="prof-email"
                      type="email"
                      className="input"
                      value={emailInput}
                      onChange={(e) => setEmailInput(e.target.value)}
                      placeholder="name@cosmochute.com"
                      required
                    />
                  </div>
                </div>

                <div style={{ paddingTop: 4, borderTop: "1px solid var(--line)" }}>
                  <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 8 }}>
                    Change password <span className="muted" style={{ fontWeight: 400 }}>(leave blank to keep current)</span>
                  </div>
                  <div className="grid-2" style={{ gap: 12 }}>
                    <div className="pw-field">
                      <input
                        type={showCurrentPw ? "text" : "password"}
                        className="input"
                        style={{ paddingRight: 44 }}
                        placeholder="Current password"
                        value={currentPw}
                        onChange={(e) => setCurrentPw(e.target.value)}
                        autoComplete="current-password"
                      />
                      <button
                        type="button"
                        className="pw-eye-btn"
                        aria-label={showCurrentPw ? "Hide current password" : "Show current password"}
                        onClick={() => setShowCurrentPw(!showCurrentPw)}
                      >
                        {showCurrentPw ? "Hide" : "Show"}
                      </button>
                    </div>
                    <div className="pw-field">
                      <input
                        type={showNewPw ? "text" : "password"}
                        className="input"
                        style={{ paddingRight: 44 }}
                        placeholder="New password"
                        value={newPw}
                        onChange={(e) => setNewPw(e.target.value)}
                        autoComplete="new-password"
                      />
                      <button
                        type="button"
                        className="pw-eye-btn"
                        aria-label={showNewPw ? "Hide new password" : "Show new password"}
                        onClick={() => setShowNewPw(!showNewPw)}
                      >
                        {showNewPw ? "Hide" : "Show"}
                      </button>
                    </div>
                  </div>
                </div>

                {(profileMsg || profileErr) && (
                  <div className={`badge ${profileErr ? "bad" : "ok"}`} style={{ padding: "6px 10px" }}>
                    {profileErr || profileMsg}
                  </div>
                )}

                <div className="between" style={{ paddingTop: 4 }}>
                  <span className="muted" style={{ fontSize: 12 }}>
                    Auth: <b>Signed in with Microsoft</b>
                  </span>
                  <button type="submit" className="btn btn-primary" disabled={profileBusy}>
                    {profileBusy ? "Saving..." : "Save changes"}
                  </button>
                </div>
              </form>
            )}

            {/* TAB 2: Appearance (Clean Icon + ON/OFF Pill Switch) */}
            {settingsTab === "appearance" && (
              <div style={{ display: "grid", gap: 12 }}>
                <div
                  style={{
                    padding: "14px 16px",
                    borderRadius: 10,
                    border: "1px solid var(--line)",
                    background: "var(--bg-subtle)",
                  }}
                >
                  <div className="between">
                    <div className="row" style={{ gap: 10 }}>
                      {theme === "dark" ? <MoonIcon size={17} /> : <SunIcon size={17} />}
                      <div>
                        <div style={{ fontSize: 14, fontWeight: 600 }}>Dark theme</div>
                        <div className="muted" style={{ fontSize: 12 }}>
                          Switch Cosmo Assistant between Light and Dark appearance
                        </div>
                      </div>
                    </div>
                    <div className="row" style={{ gap: 8 }}>
                      <SunIcon size={14} />
                      <button
                        type="button"
                        role="switch"
                        aria-checked={theme === "dark"}
                        aria-label="Dark theme switch"
                        className="toggle-switch"
                        onClick={() => applyTheme(theme === "dark" ? "light" : "dark")}
                      >
                        <span className="toggle-knob" />
                      </button>
                      <MoonIcon size={14} />
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* TAB 3: Chat History (Visible Conversation List + Time Range Filter + Delete) */}
            {settingsTab === "history" && (
              <div style={{ display: "grid", gap: 12 }}>
                <div
                  style={{
                    padding: "14px 16px",
                    borderRadius: 10,
                    border: "1px solid var(--line)",
                    background: "var(--bg-subtle)",
                  }}
                >
                  <div className="between" style={{ gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
                    <div>
                      <div style={{ fontSize: 14, fontWeight: 600 }}>Saved Chat History ({sessions.length})</div>
                      <div className="muted" style={{ fontSize: 12 }}>
                        Select a time range or delete individual conversations below.
                      </div>
                    </div>
                    {clearHistoryMsg && (
                      <span className="badge ok" style={{ fontSize: 11 }}>{clearHistoryMsg}</span>
                    )}
                  </div>

                  {/* Manual Pill Filter Buttons on Top (No dropdown) */}
                  <div className="row" style={{ gap: 6, flexWrap: "wrap", marginBottom: 12 }}>
                    {(
                      [
                        { id: "all", label: "All time" },
                        { id: "1h", label: "Last 1 hour" },
                        { id: "7d", label: "Last 7 days" },
                        { id: "30d", label: "Last 30 days" },
                      ] as const
                    ).map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        className={`filter-pill ${clearRange === opt.id ? "active" : ""}`}
                        style={{ padding: "5px 11px", fontSize: 12 }}
                        onClick={() => {
                          setClearRange(opt.id);
                          setConfirmClearChats(false);
                          setClearHistoryMsg("");
                        }}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>

                  {/* Visible Saved Chats List inside Settings with direct per-chat Delete */}
                  <div
                    style={{
                      maxHeight: 200,
                      overflowY: "auto",
                      overflowX: "hidden",
                      border: "1px solid var(--line)",
                      borderRadius: 8,
                      background: "var(--surface)",
                      marginBottom: 12,
                    }}
                  >
                    {sessions.length === 0 ? (
                      <div className="muted" style={{ padding: "14px", fontSize: 12, textAlign: "center" }}>
                        No saved conversations in your account.
                      </div>
                    ) : (
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Conversation</th>
                            <th>Messages</th>
                            <th>Updated</th>
                            <th style={{ textAlign: "right" }}>Action</th>
                          </tr>
                        </thead>
                        <tbody>
                          {sessions.map((s) => (
                            <tr key={s.session_id}>
                              <td style={{ fontWeight: 600 }}>
                                <span className="row" style={{ gap: 5 }}>
                                  {s.pinned && <PinIcon size={11} />}
                                  <span>{s.title}</span>
                                </span>
                              </td>
                              <td className="mono">{s.messages.length}</td>
                              <td className="muted" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>{s.updated_at}</td>
                              <td style={{ textAlign: "right" }}>
                                <button
                                  type="button"
                                  className="btn btn-bad"
                                  style={{ height: 26, fontSize: 11, padding: "2px 8px" }}
                                  onClick={async () => {
                                    await removeChat(s);
                                    setClearHistoryMsg(`Deleted "${s.title}".`);
                                  }}
                                >
                                  <TrashIcon size={11} />
                                  <span>Delete</span>
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>

                  <div className="between" style={{ paddingTop: 10, borderTop: "1px solid var(--line)", flexWrap: "wrap", gap: 8 }}>
                    <span className="muted" style={{ fontSize: 12 }}>
                      Deletes matching chat sessions permanently from your account.
                    </span>
                    {!confirmClearChats ? (
                      <button
                        type="button"
                        className="btn btn-bad"
                        style={{ fontSize: 12.5 }}
                        disabled={sessions.length === 0}
                        onClick={() => setConfirmClearChats(true)}
                      >
                        <TrashIcon size={13} />
                        <span>Clear selected history</span>
                      </button>
                    ) : (
                      <div className="row" style={{ gap: 8 }}>
                        <button
                          type="button"
                          className="btn btn-bad"
                          style={{ fontSize: 12.5 }}
                          onClick={clearChatsByRange}
                        >
                          <CheckIcon size={13} />
                          <span>Confirm clear</span>
                        </button>
                        <button
                          type="button"
                          className="btn"
                          style={{ fontSize: 12.5 }}
                          onClick={() => setConfirmClearChats(false)}
                        >
                          Cancel
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
