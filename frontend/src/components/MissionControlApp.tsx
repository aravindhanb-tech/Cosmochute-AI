"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";
import { loadGitHub } from "@/lib/github";
import { emptyGitHubData, type GitHubData } from "@/lib/types";
import type {
  ApprovalDoc,
  CalendarMeeting,
  ChatMessage,
  ChatSession,
  MorningBrief,
  RegisterRow,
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
import { MemoryConsent } from "./LiveToolsPanel";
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
export type MeetingFacts = {
  start: string; end: string; organizer: string; attendees: string[]; attendee_count: number; where: string;
  agenda: string; your_response: string; recurrence: string; booked_at: string; join_url: string; web_link: string;
  clashes?: Clash[];
};
export type Clash = { subject: string; start: string; end: string; organizer?: string };
export type TodayMeeting = { subject: string; start: string; end: string; where: string; organizer: string; clashes: Clash[]; join_url: string };
export type LiveNotification = {
  id: string; kind: "meeting" | "invite" | "today" | "document" | "mention" | "git" | "issue" | "message" | "share" | "waypoint"; source: string; title: string; detail: string;
  url?: string; join_url?: string; prompt?: string; at?: string; urgent?: boolean; assigned?: boolean; meeting?: MeetingFacts;
  today?: TodayMeeting[];
};

function seenTodayCard(id: string): boolean {
  try { return window.localStorage.getItem("cosmo.todayCard") === id; } catch { return false; }
}
function markTodayCard(id: string) {
  try { window.localStorage.setItem("cosmo.todayCard", id); } catch { /* private mode: shows again next load */ }
}

/** "Fri 18 Dec, 11:00–11:30" in the viewer's own time zone, with Today / Tomorrow where it helps. */
function meetingWhen(start: string, end: string): string {
  const s = new Date(start);
  const e = new Date(end);
  if (Number.isNaN(s.getTime())) return "";
  const day = new Date(s); day.setHours(0, 0, 0, 0);
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const diff = Math.round((day.getTime() - today.getTime()) / 86_400_000);
  const t = (d: Date) => d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  const label = diff === 0 ? "Today" : diff === 1 ? "Tomorrow"
    : s.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  return `${label}, ${t(s)}${Number.isNaN(e.getTime()) ? "" : `–${t(e)}`}`;
}

const RSVP: Record<string, string> = { accepted: "Accepted", tentative: "Tentative", declined: "Declined", "no response": "Not answered yet" };

function MeetingFactsView({ m }: { m: MeetingFacts }) {
  const people = m.attendees.slice(0, 5).join(", ") + (m.attendee_count > 5 ? ` and ${m.attendee_count - 5} more` : "");
  return (
    <dl className="meeting-facts">
      <dt>When</dt><dd>{meetingWhen(m.start, m.end)}{m.recurrence ? ` · ${m.recurrence}` : ""}</dd>
      {m.organizer && (<><dt>Organiser</dt><dd>{m.organizer}</dd></>)}
      {people && (<><dt>Invited</dt><dd>{people}</dd></>)}
      {m.where && (<><dt>Where</dt><dd>{m.where}</dd></>)}
      <dt>Agenda</dt><dd className="meeting-agenda">{m.agenda || "No agenda in the invite"}</dd>
      {m.your_response && m.your_response !== "organizer" && (<><dt>Your reply</dt><dd>{RSVP[m.your_response] || m.your_response}</dd></>)}
      {m.clashes && m.clashes.length > 0 && (
        <><dt>Clashes</dt><dd className="meeting-clash">{m.clashes.map((c) => `${c.subject} (${meetingWhen(c.start, c.end)})`).join("; ")}</dd></>
      )}
    </dl>
  );
}

/** "Your meetings today": what's still ahead, each with its time, and a warning on any two that overlap. */
function TodayView({ items }: { items: TodayMeeting[] }) {
  const t = (iso: string) => new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return (
    <ul className="today-list">
      {items.map((m, i) => (
        <li key={i}>
          <strong>{t(m.start)}–{t(m.end)}</strong> {m.subject}
          {m.where ? <span className="muted"> · {m.where}</span> : null}
          {m.clashes.length > 0 && <div className="meeting-clash">Overlaps {m.clashes.map((c) => c.subject).join(", ")}</div>}
        </li>
      ))}
    </ul>
  );
}

/** A desktop alert as well, when the person turned them on in the browser (shown even if this tab is in the background). */
function desktopAlert(n: LiveNotification) {
  if (typeof window === "undefined" || !("Notification" in window) || Notification.permission !== "granted") return;
  const clash = n.meeting?.clashes?.length ? ` · clashes with ${n.meeting.clashes.map((c) => c.subject).join(", ")}` : "";
  const body = n.kind === "today" ? n.detail
    : `${n.meeting ? meetingWhen(n.meeting.start, n.meeting.end) : ""}${n.kind === "invite" ? ` · ${n.detail}` : ` · ${n.detail}`}${n.kind === "invite" ? "" : clash}`;
  try {
    new Notification(n.kind === "invite" ? `New meeting: ${n.title}` : n.title, { body, tag: n.id });
  } catch {
    /* some browsers only allow notifications from a service worker: the in-app card still shows */
  }
}
export type NotificationSource = { name: string; label: string; status: "checked" | "not_connected" | "error"; count: number; note: string };

function relTime(ts?: string): string {
  if (!ts) return "";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "";
  const mins = Math.round((Date.now() - d.getTime()) / 60_000);
  if (mins < -1) return `in ${-mins} min`;
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  if (mins < 24 * 60) return `${Math.round(mins / 60)} h ago`;
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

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
  const [settingsTab, setSettingsTab] = useState<"profile" | "assistant">("profile");

  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [, setDataMode] = useState<string>("Local model – internal data");
  const [profileAvatar, setProfileAvatar] = useState<string | null>(null);

  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [notifFilter, setNotifFilter] = useState<"all" | "assigned" | "auto">("all");
  const [notifRefreshing, setNotifRefreshing] = useState(false);
  const [eventsFeed, setEventsFeed] = useState<{ time: string; channel: string; text: string }[]>([]);
  const [seenNotifIds, setSeenNotifIds] = useState<string[]>([]);
  const [liveNotifs, setLiveNotifs] = useState<LiveNotification[]>([]);
  const [notifSources, setNotifSources] = useState<NotificationSource[]>([]);
  const [notifError, setNotifError] = useState("");
  const [drawerNewIds, setDrawerNewIds] = useState<string[]>([]);
  const [meetingToasts, setMeetingToasts] = useState<LiveNotification[]>([]);
  const toastedIdsRef = useRef<Set<string> | null>(null);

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
  const [github, setGithub] = useState<GitHubData>(emptyGitHubData());
  const [toolHistory, setToolHistory] = useState<ToolHistoryItem[]>([]);

  const selectSession = (sid: string | null) => {
    activeSessionIdRef.current = sid;
    setActiveSessionId(sid);
  };

  function hydrateProfileForm(u: RoleUser) {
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
      eventsRes,
      teamsMsgRes,
      historyRes,
      githubRes,
      seenRes,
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
      apiGet<{ time: string; channel: string; text: string }[]>("/api/events", uid).catch(() => []),
      apiGet<TeamsMessage[]>("/api/teams/messages", uid).catch(() => []),
      apiGet<ToolHistoryItem[]>("/api/tool/history", uid).catch(() => []),
      loadGitHub(uid),
      apiGet<{ seen_ids: string[] }>("/api/notifications/seen", uid).catch(() => ({ seen_ids: [] })),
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
    setGithub(githubRes);
    setToolHistory(historyRes || []);
    setEventsFeed((eventsRes || []).slice(0, 12));
    setSeenNotifIds(seenRes?.seen_ids || []);
  }, []);

  useEffect(() => {
    if (!sessionUser) return;
    refresh(sessionUser.user_id);
    const timer = window.setInterval(async () => {
      const uid = sessionUser.user_id;
      try {
        const [briefRes, teamsRes, teamsMsgRes, eventsRes, seenRes] = await Promise.all([
          apiGet<MorningBrief>("/api/briefing", uid),
          apiGet<TeamsCard[]>("/api/teams", uid),
          apiGet<TeamsMessage[]>("/api/teams/messages", uid).catch(() => []),
          apiGet<{ time: string; channel: string; text: string }[]>("/api/events", uid).catch(() => []),
          apiGet<{ seen_ids: string[] }>("/api/notifications/seen", uid).catch(() => ({ seen_ids: [] })),
        ]);
        setBriefing(briefRes);
        setTeamsCards(teamsRes);
        setTeamsMessages(teamsMsgRes || []);
        setEventsFeed((eventsRes || []).slice(0, 12));
        setSeenNotifIds(seenRes?.seen_ids || []);
      } catch {
        // Ignore transient poll errors
      }
    }, 20000);
    return () => window.clearInterval(timer);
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
    // End the bound Microsoft session on the backend before dropping the local token.
    apiPost("/api/auth/microsoft/signout", {}).catch(() => undefined);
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
    if (splitSessionId === s.session_id) {
      setSplitSessionId(null);
    }
    setMenuSessionId(null);
  }

  // Live notifications: declared before any early return so hook order never changes.
  async function loadLiveNotifs(force = false) {
    if (!sessionUser) return;
    try {
      const r = await apiGet<{ items: LiveNotification[]; sources?: NotificationSource[] }>(
        `/api/aios/notifications?tz=${-new Date().getTimezoneOffset()}${force ? "&refresh=1" : ""}`, sessionUser.user_id);
      const items = r.items || [];
      setLiveNotifs(items);
      setNotifSources(r.sources || []);
      // A meeting someone just booked with you (or one about to start) pops up straight away, once per meeting.
      const meetingItems = items.filter((n) => ((n.kind === "invite" || n.kind === "meeting") && n.meeting) || (n.kind === "today" && n.today?.length));
      if (toastedIdsRef.current === null) {
        // First load after sign-in: only invites booked in the last 15 minutes pop up; older ones wait in the drawer.
        toastedIdsRef.current = new Set(meetingItems
          .filter((n) => !(n.kind === "invite" && Date.now() - new Date(n.meeting?.booked_at || 0).getTime() < 15 * 60_000)
            && !(n.kind === "today" && !seenTodayCard(n.id)) && !(n.kind === "meeting"))
          .map((n) => n.id));
      }
      const fresh = meetingItems.filter((n) => !toastedIdsRef.current!.has(n.id));
      fresh.forEach((n) => toastedIdsRef.current!.add(n.id));
      fresh.forEach((n) => { if (n.kind === "today") markTodayCard(n.id); desktopAlert(n); });
      if (fresh.length) setMeetingToasts((prev) => [...fresh, ...prev].slice(0, 3));
      setNotifError("");
    } catch (e) {
      setNotifError(e instanceof Error ? e.message : "Notifications couldn't be checked just now.");
    }
  }

  useEffect(() => {
    if (!sessionUser) return;
    void loadLiveNotifs();
    const t = window.setInterval(() => void loadLiveNotifs(), 30_000);
    return () => window.clearInterval(t);
  }, [sessionUser?.user_id]); // eslint-disable-line react-hooks/exhaustive-deps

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
    meeting?: MeetingFacts;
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

  const myHandle = (actor.handle || "").toLowerCase();
  const seenSet = new Set(seenNotifIds);
  const drawerNewSet = new Set(drawerNewIds);

  // Live feed from the person's own sources: imminent meetings, released documents, Teams mentions, PR/MR/CI updates.
  const notificationsList: NotificationEntry[] = liveNotifs.map((n) => {
    const assigned = n.kind === "meeting" || n.kind === "invite" || n.kind === "mention" || n.kind === "message" || n.kind === "share" || !!n.assigned || /review requested|assigned|you opened/i.test(n.detail || "");
    return {
      id: n.id,
      category: assigned ? ("assigned" as const) : ("auto" as const),
      toolId: n.source === "SharePoint" || n.source === "OneDrive" ? "m365" : n.source === "GitLab" ? "gitlab" : n.source === "GitHub" ? "github"
        : n.source === "WayPoint" ? "waypoint" : "teams",
      meeting: n.meeting,
      badge: n.kind === "invite" ? "New invite" : n.kind === "meeting" ? (n.detail.startsWith("In progress") ? "Now" : "Soon")
        : n.kind === "document" ? (n.source === "WayPoint" ? "New" : "Released")
        : n.kind === "mention" ? "Mention" : n.kind === "message" ? "Message" : n.kind === "share" ? "Shared" : n.kind === "issue" ? "Issue" : n.source,
      tone: (n.kind === "meeting" || n.kind === "invite" || /fail/i.test(n.title) ? "warn" : n.kind === "document" ? "ok" : "neutral") as "ok" | "warn" | "neutral",
      title: n.title,
      detail: n.detail,
      time: relTime(n.at),
      prompt: n.prompt || `Tell me about ${n.title}`,
    };
  });

  const unseenCount = notificationsList.filter((n) => !seenSet.has(n.id)).length;
  const assignedNotifsCount = notificationsList.filter((n) => n.category === "assigned").length;
  const visibleNotifications =
    notifFilter === "all"
      ? notificationsList
      : notificationsList.filter((n) => n.category === notifFilter);

  async function markNotifsAsSeen(ids: string[]) {
    if (!sessionUser || ids.length === 0) return;
    setSeenNotifIds((prev) => Array.from(new Set([...prev, ...ids])));
    try {
      const res = await apiPost<{ ok: boolean; seen_ids: string[] }>("/api/notifications/seen", {
        user: sessionUser.user_id,
        notif_ids: ids,
      });
      if (res?.seen_ids) {
        setSeenNotifIds(res.seen_ids);
      }
    } catch {
      // Keep optimistic seen state
    }
  }

  function openNotificationsDrawer() {
    const newNow = notificationsList.filter((n) => !seenSet.has(n.id)).map((n) => n.id);
    setDrawerNewIds(newNow);
    setNotificationsOpen(true);
    const allIds = notificationsList.map((n) => n.id);
    if (allIds.length > 0) {
      markNotifsAsSeen(allIds);
    }
  }

  function openNotificationInChat(n: NotificationEntry) {
    markNotifsAsSeen([n.id]);
    setNotificationsOpen(false);
    selectSession(null);
    setDraftMessages([]);
    setPendingPrompt(n.prompt);
    setTab("ask");
  }

  async function triggerHourlyRefresh() {
    setNotifRefreshing(true);
    try {
      await loadLiveNotifs(true);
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
            title="Apps · Click to open, or drag into Assistant for split view"
          >
            <span className="nav-btn-left">
              <ToolsGridIcon size={15} />
              {!sidebarCollapsed && <span>Apps</span>}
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
            aria-label="Open notifications and live activity"
            title="Live notifications & assigned items"
            onClick={openNotificationsDrawer}
          >
            <BellIcon size={16} />
            <span className="hide-sm">Notifications</span>
            {unseenCount > 0 && (
              <span className="notif-count-badge">{unseenCount}</span>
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
              sessionId={activeSessionId}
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
              github={github}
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
              github={github}
              toolHistory={toolHistory}
              onRefresh={() => refresh(actor.user_id)}
            />
          )}
        </main>
      </div>

      {/* Right-Side Hourly Notifications, Assignments & AI Performance Drawer */}
      {meetingToasts.length > 0 && (
        <div className="meeting-toasts" role="region" aria-label="New meetings" aria-live="polite">
          {meetingToasts.map((n) => (
            <div key={n.id} className="meeting-toast">
              <div className="between" style={{ gap: 8 }}>
                <span className={`badge ${n.kind === "invite" ? "ok" : n.kind === "today" && !n.urgent ? "ok" : "warn"}`} style={{ fontSize: 10.5 }}>
                  {n.kind === "invite" ? "New meeting invite" : n.kind === "today" ? "Today" : n.detail}
                </span>
                <button type="button" className="meeting-toast-close" aria-label="Dismiss"
                  onClick={() => setMeetingToasts((prev) => prev.filter((x) => x.id !== n.id))}>×</button>
              </div>
              <div className="meeting-toast-title">{n.title}</div>
              {(n.kind === "invite" || n.kind === "today") && <div className="muted" style={{ fontSize: 12 }}>{n.detail}</div>}
              {n.meeting && <MeetingFactsView m={n.meeting} />}
              {n.kind === "today" && n.today && <TodayView items={n.today} />}
              <div className="row" style={{ gap: 12, marginTop: 4, alignItems: "center" }}>
                <button type="button" className="btn btn-primary" style={{ fontSize: 12 }}
                  onClick={() => {
                    setMeetingToasts((prev) => prev.filter((x) => x.id !== n.id));
                    markNotifsAsSeen([n.id]);
                    selectSession(null);
                    setDraftMessages([]);
                    setPendingPrompt(n.prompt || `Prepare me for the meeting ${n.title}`);
                    setTab("ask");
                  }}>{n.kind === "today" ? "Show my day" : "Prepare me for it"}</button>
                {n.meeting?.join_url && (
                  <a className="text-link" style={{ fontSize: 12 }} href={n.meeting.join_url} target="_blank" rel="noreferrer">Join the Teams meeting</a>
                )}
                {!n.meeting?.join_url && n.meeting?.web_link && (
                  <a className="text-link" style={{ fontSize: 12 }} href={n.meeting.web_link} target="_blank" rel="noreferrer">Open in Outlook</a>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {notificationsOpen && (
        <div className="notif-backdrop" onClick={() => setNotificationsOpen(false)}>
          <aside className="notif-drawer" onClick={(e) => e.stopPropagation()} aria-label="Notifications">
            <div className="between" style={{ paddingBottom: 10, borderBottom: "1px solid var(--line)" }}>
              <div className="row" style={{ gap: 8 }}>
                <BellIcon size={17} />
                <div>
                  <div style={{ fontSize: 15, fontWeight: 700 }}>Notifications &amp; Activity</div>
                  {typeof window !== "undefined" && "Notification" in window && Notification.permission === "default" && (
                    <button type="button" className="text-link" style={{ fontSize: 11.5, padding: 0, background: "none", border: 0 }}
                      onClick={() => void Notification.requestPermission()}>Turn on desktop alerts for meetings</button>
                  )}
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
                <span style={{ fontSize: 12, fontWeight: 700 }}>Live updates from your apps</span>
                <button
                  type="button"
                  className="filter-pill active"
                  disabled={notifRefreshing}
                  onClick={triggerHourlyRefresh}
                >
                  {notifRefreshing ? "Checking..." : "Check now"}
                </button>
              </div>
              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                <span className="badge ok">{unseenCount} unread</span>
                <span className="badge">{assignedNotifsCount} for you</span>
                <span className="badge">{coreToolsConnected} synced apps</span>
              </div>
              {notifSources.length > 0 && (
                <div className="muted" style={{ fontSize: 11, marginTop: 6, lineHeight: 1.5 }}>
                  {notifSources.map((x) => (
                    <div key={x.name} title={x.note}>
                      {x.status === "checked" ? "✓" : x.status === "error" ? "!" : "–"} {x.label}:{" "}
                      {x.status === "checked" ? `${x.count} new` : x.note}
                    </div>
                  ))}
                </div>
              )}
              {notifError && <div className="muted" style={{ fontSize: 11, marginTop: 6 }}>{notifError}</div>}
            </div>

            {/* Filter Pills */}
            <div className="row" style={{ gap: 6 }}>
              {(
                [
                  { id: "all", label: `All (${notificationsList.length})` },
                  { id: "assigned", label: `For you (${assignedNotifsCount})` },
                  { id: "auto", label: `Updates (${notificationsList.length - assignedNotifsCount})` },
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
                  {notificationsList.length === 0 ? "Nothing new from your connected apps right now." : "No notifications in this filter right now."}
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
                      <span className="row" style={{ gap: 4, flexShrink: 0 }}>
                        {drawerNewSet.has(n.id) && (
                          <span className="badge ok" style={{ fontSize: 10 }}>New</span>
                        )}
                        <span className={`badge ${n.tone === "neutral" ? "" : n.tone}`} style={{ fontSize: 10 }}>
                          {n.badge}
                        </span>
                      </span>
                    </div>
                    <div className="muted" style={{ fontSize: 11.5, textAlign: "left", lineHeight: 1.4 }}>
                      {n.detail}
                    </div>
                    {n.meeting && <MeetingFactsView m={n.meeting} />}
                    <div className="between" style={{ width: "100%", marginTop: 2 }}>
                      <span className="muted" style={{ fontSize: 10.5 }}>{n.time}</span>
                      <span style={{ fontSize: 11, fontWeight: 600, color: "var(--accent)" }}>{n.meeting ? "Prepare me for it →" : "Open in chat →"}</span>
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

            {/* Top Filter Tab Buttons (Profile & Account includes Appearance · Assistant) */}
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
                  { id: "assistant", label: "Assistant" },
                ] as const
              ).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`btn ${settingsTab === t.id ? "btn-primary" : ""}`}
                  style={{ fontSize: 12.5, padding: "6px 14px", borderRadius: 999 }}
                  onClick={() => setSettingsTab(t.id)}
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

            {/* TAB 1: Profile, Account & Light/Dark Appearance */}
            {settingsTab === "profile" && (
              <div style={{ display: "grid", gap: 14 }}>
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

                {/* Theme Switch right inside Profile & Account tab */}
                <div
                  style={{
                    padding: "13px 16px",
                    borderRadius: 10,
                    border: "1px solid var(--line)",
                    background: "var(--bg-subtle)",
                  }}
                >
                  <div className="between">
                    <div className="row" style={{ gap: 10 }}>
                      {theme === "dark" ? <MoonIcon size={17} /> : <SunIcon size={17} />}
                      <div>
                        <div style={{ fontSize: 13.5, fontWeight: 600 }}>Appearance</div>
                        <div className="muted" style={{ fontSize: 12 }}>
                          Switch between Light and Dark theme ({theme === "dark" ? "Dark" : "Light"} active)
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

                <div className="card" style={{ fontSize: 12.5, marginBottom: 0 }}>
                  <div><b>Role:</b> {sessionUser?.role}</div>
                  {sessionUser?.email && <div style={{ marginTop: 3 }}><b>Account:</b> <span className="mono">{sessionUser.email}</span></div>}
                  <div className="muted" style={{ marginTop: 4 }}>
                    Identity, email and password are managed by Microsoft Entra ID. Signed in with Microsoft.
                  </div>
                </div>
              </div>
            )}

            {settingsTab === "assistant" && (
              <div style={{ display: "grid", gap: 12, padding: "14px 16px", border: "1px solid var(--line)", borderRadius: 12 }}>
                <MemoryConsent user={actor.user_id} />
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
