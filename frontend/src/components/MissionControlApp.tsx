"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";
import type {
  ApprovalDoc,
  ChatMessage,
  ChatSession,
  GitIssue,
  GraphSnapshot,
  MergeRequest,
  MorningBrief,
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
import { CloseIcon } from "./AppIcons";
import { AskAndPlanConsole } from "./AskAndPlanConsole";
import { ConnectedAppsView } from "./ConnectedAppsView";
import { PlanGraphViewer } from "./PlanGraphViewer";
import { SignInPage } from "./SignInPage";

type TabId = "ask" | "tools" | "workflows";

function roleInitials(role: string): string {
  const words = role.replace(/[^A-Za-z0-9 ]+/g, " ").trim().split(/\s+/);
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  return role.slice(0, 2).toUpperCase();
}

function NavIcon({ id }: { id: TabId }) {
  if (id === "ask") {
    return (
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
      </svg>
    );
  }
  if (id === "tools") {
    return (
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <path d="M12 22v-5" />
        <path d="M9 8V2" />
        <path d="M15 8V2" />
        <path d="M18 8v5a6 6 0 0 1-12 0V8Z" />
      </svg>
    );
  }
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="6" cy="6" r="3" />
      <circle cx="6" cy="18" r="3" />
      <circle cx="18" cy="12" r="3" />
      <path d="M8.5 7.5 15.5 10.5M8.5 16.5 15.5 13.5" />
    </svg>
  );
}

export function MissionControlApp() {
  const [sessionUser, setSessionUser] = useState<RoleUser | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [tab, setTab] = useState<TabId>("ask");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const accountRef = useRef<HTMLDivElement | null>(null);

  // Persistent Chat History state
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const activeSessionIdRef = useRef<string | null>(null);
  const [draftMessages, setDraftMessages] = useState<ChatMessage[]>([]);

  const selectSession = (sid: string | null) => {
    activeSessionIdRef.current = sid;
    setActiveSessionId(sid);
  };
  const [menuSessionId, setMenuSessionId] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");

  // Connected Tools & Live Workspace State
  const [tools, setTools] = useState<ToolConnection[]>([]);
  const [selectedTool, setSelectedTool] = useState<string>("m365");
  const [toolViewMode, setToolViewMode] = useState<"hub" | "app">("hub");
  const [briefing, setBriefing] = useState<MorningBrief | null>(null);
  const [externalPrompt, setExternalPrompt] = useState<{ id: number; text: string } | null>(null);
  const [milestones, setMilestones] = useState<WaypointMilestone[]>([]);
  const [crs, setCrs] = useState<WaypointCR[]>([]);
  const [docs, setDocs] = useState<ApprovalDoc[]>([]);
  const [parameters, setParameters] = useState<TrackedParameter[]>([]);
  const [teamsCards, setTeamsCards] = useState<TeamsCard[]>([]);
  const [registerRows, setRegisterRows] = useState<RegisterRow[]>([]);
  const [mrs, setMrs] = useState<MergeRequest[]>([]);
  const [issues, setIssues] = useState<GitIssue[]>([]);
  const [repo, setRepo] = useState<Record<string, string>>({});
  const [workflows, setWorkflows] = useState<WorkflowRecord[]>([]);
  const [selectedWorkflowId, setSelectedWorkflowId] = useState<string | null>(null);
  const [teamDirectory, setTeamDirectory] = useState<TeamMember[]>([]);

  useEffect(() => {
    const savedTheme = localStorage.getItem("cosmo-theme");
    const initialTheme: "light" | "dark" = savedTheme === "dark" ? "dark" : "light";
    setTheme(initialTheme);
    document.documentElement.setAttribute("data-theme", initialTheme);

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
        // Restore per-user navigation state BEFORE rendering so page refresh preserves exact view & chat
        try {
          const navRaw = localStorage.getItem(`cosmo-nav-${parsedUser.user_id}`);
          if (navRaw) {
            const nav = JSON.parse(navRaw) as {
              tab?: TabId;
              activeSessionId?: string | null;
              selectedTool?: string;
              toolViewMode?: "hub" | "app";
              selectedWorkflowId?: string | null;
            };
            if (nav.tab === "ask" || nav.tab === "tools" || nav.tab === "workflows") setTab(nav.tab);
            if (nav.activeSessionId) {
              activeSessionIdRef.current = nav.activeSessionId;
              setActiveSessionId(nav.activeSessionId);
            }
            if (nav.selectedTool) setSelectedTool(nav.selectedTool);
            if (nav.toolViewMode === "hub" || nav.toolViewMode === "app") setToolViewMode(nav.toolViewMode);
            if (nav.selectedWorkflowId) setSelectedWorkflowId(nav.selectedWorkflowId);
          }
        } catch {
          // Ignore malformed nav state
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
          // Keep locally restored session on transient backend reboot so F5 refresh doesn't drop user
          if (parsedUser) setSessionUser(parsedUser);
        })
        .finally(() => setAuthChecked(true));
    } else {
      setAuthChecked(true);
    }
  }, []);

  // Persist current tab, chat thread, active tool space, and workflow selection across F5 refreshes
  useEffect(() => {
    if (!sessionUser || !authChecked) return;
    try {
      localStorage.setItem(
        `cosmo-nav-${sessionUser.user_id}`,
        JSON.stringify({
          tab,
          activeSessionId,
          selectedTool,
          toolViewMode,
          selectedWorkflowId,
        })
      );
    } catch {
      // Ignore storage quota errors
    }
  }, [sessionUser, authChecked, tab, activeSessionId, selectedTool, toolViewMode, selectedWorkflowId]);

  useEffect(() => {
    function handleOutside(e: MouseEvent) {
      if (accountRef.current && !accountRef.current.contains(e.target as Node)) {
        setAccountOpen(false);
      }
    }
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, []);

  function applyTheme(next: "light" | "dark") {
    setTheme(next);
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("cosmo-theme", next);
  }

  const refresh = useCallback(async (uid: string) => {
    const [toolList, briefData, wp, ap, params, tm, reg, mrList, issList, rp, wfList, chatList, teamDir] = await Promise.all([
      apiGet<ToolConnection[]>("/api/tools", uid),
      apiGet<MorningBrief>("/api/briefing", uid),
      apiGet<{ milestones: WaypointMilestone[]; change_requests: WaypointCR[] }>("/api/waypoint", uid),
      apiGet<ApprovalDoc[]>("/api/approvals", uid),
      apiGet<TrackedParameter[]>("/api/parameters", uid),
      apiGet<TeamsCard[]>("/api/teams", uid),
      apiGet<RegisterRow[]>("/api/register", uid),
      apiGet<MergeRequest[]>("/api/mrs", uid),
      apiGet<GitIssue[]>("/api/issues", uid),
      apiGet<Record<string, string>>("/api/repo", uid),
      apiGet<WorkflowRecord[]>("/api/workflows", uid),
      apiGet<ChatSession[]>("/api/chats", uid),
      apiGet<TeamMember[]>("/api/team/directory", uid),
    ]);
    setTools(toolList);
    setBriefing(briefData);
    setMilestones(wp.milestones);
    setCrs(wp.change_requests);
    setDocs(ap);
    setParameters(params);
    setTeamsCards(tm);
    setRegisterRows(reg);
    setMrs(mrList);
    setIssues(issList);
    setRepo(rp);
    setWorkflows(wfList);
    setSessions(chatList);
    setTeamDirectory(teamDir);
  }, []);

  useEffect(() => {
    if (sessionUser) {
      refresh(sessionUser.user_id);
    }
  }, [sessionUser, refresh]);

  function handleSignedIn(user: RoleUser, token: string) {
    localStorage.setItem("cosmo-token", token);
    localStorage.setItem("cosmo-user", JSON.stringify(user));
    setSessionUser(user);
    selectSession(null);
    setDraftMessages([]);
    setTab("ask");
  }

  function handleSignOut() {
    localStorage.removeItem("cosmo-token");
    localStorage.removeItem("cosmo-user");
    setAccountOpen(false);
    setSettingsOpen(false);
    setToolViewMode("hub");
    setSessionUser(null);
  }

  async function handleToggleConnectTool(toolId: string, nextConnected: boolean) {
    if (!sessionUser) return;
    const endpoint = nextConnected ? "/api/tools/connect" : "/api/tools/disconnect";
    const updated = await apiPost<ToolConnection[]>(endpoint, { user: sessionUser.user_id, tool_id: toolId });
    setTools(updated);
    await refresh(sessionUser.user_id);
  }

  async function handleOpenToolWorkspace(toolId: string) {
    setSelectedTool(toolId);
    setToolViewMode("app");
    setTab("tools");
    if (sessionUser) {
      const target = tools.find((t) => t.tool_id === toolId);
      if (target && !target.connected) {
        await handleToggleConnectTool(toolId, true);
      }
    }
  }

  function handleRunPromptFromTool(prompt: string) {
    selectSession(null);
    setDraftMessages([]);
    setTab("ask");
    setExternalPrompt({ id: Date.now(), text: prompt });
  }

  function handleOpenWorkflow(wfId: string) {
    setSelectedWorkflowId(wfId);
    setTab("workflows");
  }

  async function handleCreateAppWorkflow(toolId: string) {
    if (!sessionUser) return;
    const tName = tools.find((t) => t.tool_id === toolId)?.name || toolId;
    const created = await apiPost<WorkflowRecord>("/api/workflows/save", {
      user: sessionUser.user_id,
      name: `${tName} Automation`,
      description: `Automated workflow triggered from ${tName}`,
      trigger_mode: "automation",
      active: true,
      nodes: [
        {
          id: "n1",
          toolId,
          kind: "Trigger",
          action: toolId === "m365" ? "on_file_upload" : "check_requirement",
          title: `${tName} Trigger`,
          subtitle: `Watch ${tName} events`,
          config: {},
          x: 60,
          y: 140,
          inputs: ["Event"],
          outputs: ["Payload"],
        },
        {
          id: "n2",
          toolId: "ai",
          kind: "Check",
          action: "parse_and_authorize",
          title: "AI Check & Permissions",
          subtitle: "Validate rules & extract delta",
          config: {},
          x: 340,
          y: 140,
          inputs: ["Payload"],
          outputs: ["Result"],
        },
        {
          id: "n3",
          toolId: toolId === "teams" ? "waypoint" : "teams",
          kind: "Notify",
          action: "send_channel_card",
          title: toolId === "teams" ? "Update WayPoint" : "Notify Teams",
          subtitle: "Send status update",
          config: {},
          x: 620,
          y: 140,
          inputs: ["Result"],
          outputs: ["Notification"],
        },
      ],
      edges: [
        { id: "e1", from: "n1", to: "n2", label: "then" },
        { id: "e2", from: "n2", to: "n3", label: "if ready" },
      ],
    });
    await refresh(sessionUser.user_id);
    setSelectedWorkflowId(created.workflow_id);
    setTab("workflows");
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
    const updated = await apiPost<ChatSession>("/api/chats/update", {
      user: sessionUser.user_id,
      session_id: currentId,
      messages: nextMsgs,
    });
    setSessions((prev) => prev.map((s) => (s.session_id === updated.session_id ? updated : s)));
  }

  async function togglePinChat(s: ChatSession) {
    if (!sessionUser) return;
    const updated = await apiPost<ChatSession>("/api/chats/update", {
      user: sessionUser.user_id,
      session_id: s.session_id,
      pinned: !s.pinned,
    });
    setSessions((prev) => {
      const next = prev.map((x) => (x.session_id === updated.session_id ? updated : x));
      return next.sort((a, b) => Number(b.pinned) - Number(a.pinned));
    });
    setMenuSessionId(null);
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

  if (!authChecked) {
    return (
      <div className="signin-wrap" style={{ alignItems: "center", justifyContent: "center" }}>
        <div className="card">Loading Cosmochute...</div>
      </div>
    );
  }

  if (!sessionUser) {
    return <SignInPage onSignedIn={handleSignedIn} />;
  }

  const actor = sessionUser;
  const connectedCount = tools.filter((t) => t.connected).length;

  const navItems: { id: TabId; label: string; count?: number }[] = [
    { id: "ask", label: "Assistant" },
    { id: "tools", label: "Connect tools", count: connectedCount || undefined },
    { id: "workflows", label: "Workflows" },
  ];

  const activeTitle = navItems.find((n) => n.id === tab)?.label || "Assistant";
  const activeChat = sessions.find((s) => s.session_id === activeSessionId);
  const currentMessages = activeChat ? activeChat.messages : draftMessages;
  const pinnedChats = sessions.filter((s) => s.pinned);
  const recentChats = sessions.filter((s) => !s.pinned);

  const renderChatRow = (s: ChatSession) => {
    const isActive = tab === "ask" && activeSessionId === s.session_id;
    return (
      <div key={s.session_id} className={`chat-row ${isActive ? "active" : ""}`}>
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
              onClick={() => {
                selectSession(s.session_id);
                setTab("ask");
                setMenuSessionId(null);
                if (window.innerWidth <= 768) setSidebarCollapsed(true);
              }}
              title={s.title}
            >
              {s.pinned && <span style={{ fontSize: 11 }}>📌</span>}
              <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{s.title}</span>
            </button>
            <button
              className="chat-more-btn"
              aria-label="Chat options"
              onClick={(e) => {
                e.stopPropagation();
                setMenuSessionId(menuSessionId === s.session_id ? null : s.session_id);
              }}
            >
              ⋯
            </button>
            {menuSessionId === s.session_id && (
              <div className="chat-popover">
                <button
                  className="menu-item"
                  onClick={() => {
                    setRenamingId(s.session_id);
                    setRenameText(s.title);
                    setMenuSessionId(null);
                  }}
                >
                  Rename
                </button>
                <button className="menu-item" onClick={() => togglePinChat(s)}>
                  {s.pinned ? "Unpin" : "Pin"}
                </button>
                <button className="menu-item danger" onClick={() => removeChat(s)}>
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
          {!sidebarCollapsed && <span className="sidebar-brand">Cosmochute</span>}
          <button
            className="icon-btn"
            onClick={() => setSidebarCollapsed(!sidebarCollapsed)}
            title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
              <rect x="3" y="3" width="18" height="18" rx="2" />
              <line x1="9" y1="3" x2="9" y2="21" />
            </svg>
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
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <line x1="12" y1="5" x2="12" y2="19" />
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
          {!sidebarCollapsed && <span>New chat</span>}
        </button>

        {navItems.map((item) => (
          <button
            key={item.id}
            className={`nav-btn ${tab === item.id ? "active" : ""}`}
            title={item.label}
            onClick={() => {
              if (item.id === "tools") setToolViewMode("hub");
              setTab(item.id);
              if (window.innerWidth <= 768) setSidebarCollapsed(true);
            }}
          >
            <span className="nav-btn-left">
              <NavIcon id={item.id} />
              {!sidebarCollapsed && <span>{item.label}</span>}
            </span>
            {!sidebarCollapsed && item.count ? <span className="badge ok">{item.count}</span> : null}
            {sidebarCollapsed && item.count ? <span className="rail-dot" /> : null}
          </button>
        ))}

        {!sidebarCollapsed && (
          <div className="chat-history-scroll">
            {pinnedChats.length > 0 && (
              <>
                <div className="chat-section-label">Pinned</div>
                {pinnedChats.map(renderChatRow)}
              </>
            )}
            <div className="chat-section-label">Chats</div>
            {recentChats.length === 0 && pinnedChats.length === 0 ? (
              <div className="muted" style={{ fontSize: 12, padding: "4px 8px" }}>
                No conversations yet
              </div>
            ) : (
              recentChats.map(renderChatRow)
            )}
          </div>
        )}

        <div className="sidebar-account" ref={accountRef}>
          {accountOpen && (
            <div className="account-menu">
              <div style={{ padding: "6px 9px", borderBottom: "1px solid var(--line)", marginBottom: 4 }}>
                <div style={{ fontSize: 12, fontWeight: 600 }}>{actor.role}</div>
                {actor.email && (
                  <div className="muted mono" style={{ fontSize: 11 }}>
                    {actor.email}
                  </div>
                )}
              </div>
              <button
                className="menu-item"
                onClick={() => {
                  setAccountOpen(false);
                  setSettingsOpen(true);
                }}
              >
                <span>Settings</span>
              </button>
              <button className="menu-item danger" onClick={handleSignOut}>
                <span>Sign out</span>
              </button>
            </div>
          )}

          <button
            type="button"
            className="account-trigger"
            onClick={() => setAccountOpen(!accountOpen)}
            aria-expanded={accountOpen}
            title={actor.role}
          >
            <span className="avatar-circle">{roleInitials(actor.role)}</span>
            {!sidebarCollapsed && (
              <>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 600, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                    {actor.role}
                  </div>
                  <div className="muted" style={{ fontSize: 11, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                    {actor.email || actor.team_space}
                  </div>
                </div>
                <span className="muted" style={{ fontSize: 12 }}>
                  ⋯
                </span>
              </>
            )}
          </button>
        </div>
      </aside>

      <div className="content-col">
        <header className="topbar">
          <button
            className="icon-btn mobile-drawer-btn"
            onClick={() => setSidebarCollapsed(!sidebarCollapsed)}
            aria-label="Open menu"
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
              <rect x="3" y="3" width="18" height="18" rx="2" />
              <line x1="9" y1="3" x2="9" y2="21" />
            </svg>
          </button>
          <span style={{ fontWeight: 600, fontSize: 14 }}>{activeTitle}</span>
          <span className="badge hide-sm">{actor.role}</span>
        </header>

        <main className={`main-pane ${tab === "ask" ? "claude-mode" : ""}`}>
          {tab === "ask" && (
            <AskAndPlanConsole
              actor={actor}
              tools={tools}
              briefing={briefing}
              externalPrompt={externalPrompt}
              messages={currentMessages}
              onMessagesChange={handleMessagesChange}
              onStateChanged={() => refresh(actor.user_id)}
              onToggleConnectTool={handleToggleConnectTool}
              onOpenToolWorkspace={handleOpenToolWorkspace}
              onOpenWorkflow={handleOpenWorkflow}
            />
          )}
          {tab === "tools" && (
            <div className="content-max">
              <ConnectedAppsView
                actor={actor}
                tools={tools}
                workflows={workflows}
                selectedTool={selectedTool}
                viewMode={toolViewMode}
                onSelectTool={setSelectedTool}
                onViewModeChange={setToolViewMode}
                onToggleConnect={handleToggleConnectTool}
                onOpenWorkflow={handleOpenWorkflow}
                onCreateAppWorkflow={handleCreateAppWorkflow}
                onAskPrompt={handleRunPromptFromTool}
                teamDirectory={teamDirectory}
                meetings={briefing?.meetings || []}
                milestones={milestones}
                crs={crs}
                docs={docs}
                parameters={parameters}
                teamsCards={teamsCards}
                registerRows={registerRows}
                mrs={mrs}
                issues={issues}
                repo={repo}
                onStateChanged={() => refresh(actor.user_id)}
              />
            </div>
          )}
          {tab === "workflows" && (
            <div className="content-max" style={{ maxWidth: 1220 }}>
              <PlanGraphViewer
                actor={actor}
                workflows={workflows}
                selectedWorkflowId={selectedWorkflowId}
                onSelectWorkflowId={setSelectedWorkflowId}
                tools={tools}
                onToggleConnectTool={handleToggleConnectTool}
                onOpenToolWorkspace={handleOpenToolWorkspace}
                onStateChanged={() => refresh(actor.user_id)}
              />
            </div>
          )}
        </main>
      </div>

      {/* Clean Settings Modal: Icon-only Close, Appearance strictly inside Settings, NO profile card, NO Reset workspace */}
      {settingsOpen && (
        <div className="modal-backdrop" onClick={() => setSettingsOpen(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="between" style={{ marginBottom: 14 }}>
              <h3 style={{ margin: 0, fontSize: 16 }}>Settings</h3>
              <button
                type="button"
                className="icon-btn"
                onClick={() => setSettingsOpen(false)}
                aria-label="Close settings"
                title="Close"
              >
                <CloseIcon size={17} />
              </button>
            </div>

            <div className="between" style={{ padding: "10px 0", borderTop: "1px solid var(--line)", borderBottom: "1px solid var(--line)" }}>
              <div>
                <div style={{ fontWeight: 600, fontSize: 13.5 }}>Appearance</div>
                <div className="muted" style={{ fontSize: 12 }}>Choose your interface theme</div>
              </div>
              <div className="theme-segmented">
                <button
                  type="button"
                  className={`theme-seg-btn ${theme === "light" ? "active" : ""}`}
                  onClick={() => applyTheme("light")}
                >
                  Light
                </button>
                <button
                  type="button"
                  className={`theme-seg-btn ${theme === "dark" ? "active" : ""}`}
                  onClick={() => applyTheme("dark")}
                >
                  Dark
                </button>
              </div>
            </div>

            <div className="between" style={{ paddingTop: 14 }}>
              <span className="muted" style={{ fontSize: 12 }}>Session</span>
              <button type="button" className="btn btn-bad" onClick={handleSignOut}>
                Sign out
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
