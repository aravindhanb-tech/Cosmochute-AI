import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, Outlet, useNavigate, useRouterState } from "@tanstack/react-router";
import { apiBase, isDesktop, modKey } from "../lib/platform";
import { useCosmo } from "../lib/store";
import { useTheme } from "../lib/theme";
import { CommandBar } from "./CommandBar";
import { Conversation } from "./Conversation";
import {
  ApprovalIcon,
  ChatIcon,
  CloseIcon,
  LogOutIcon,
  MicrosoftLogo,
  MoonIcon,
  MoreIcon,
  PanelLeftIcon,
  PlusIcon,
  SearchIcon,
  SunIcon,
} from "./Icons";
import { ApprovalReview, Inspector } from "./Inspector";

function SignIn() {
  const { auth, signInError, session } = useCosmo();
  const returnTo = window.location.origin + window.location.pathname;
  return (
    <div className="signin-page">
      <header className="topbar">
        <span className="topbar-title">Cosmo Assistant</span>
      </header>
      <main className="signin">
        <div className="signin-card">
          <h1>Sign in to Cosmo Assistant</h1>
          <p className="muted">The engineering assistant for Teams, SharePoint, WayPoint and GitLab · sign in with your Microsoft work account</p>
          {signInError && (
            <p className="error" role="alert">
              {signInError}
            </p>
          )}
          <a className="btn btn-soft btn-wide" href={auth.backendSignInUrl(returnTo)} aria-disabled={session === undefined}>
            <MicrosoftLogo />
            Sign in with Microsoft
          </a>
          <p className="muted small">
            Works with your own access · every change waits for your approval ·{" "}
            {isDesktop ? "your session is kept in this computer's keychain" : "your session lasts until you close this tab"}
          </p>
        </div>
      </main>
    </div>
  );
}

function Toasts() {
  const { toasts, dismissToast } = useCosmo();
  return (
    <div className="toasts" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className={`toast toast-${t.tone}`} role="status">
          <div>
            <strong>{t.title}</strong>
            {t.detail && <div className="small">{t.detail}</div>}
          </div>
          <button className="icon-btn" aria-label="Dismiss notification" onClick={() => dismissToast(t.id)}>
            <CloseIcon size={14} />
          </button>
        </div>
      ))}
    </div>
  );
}

const STATUS_LABEL = { open: "Live", connecting: "Connecting", reconnecting: "Reconnecting", closed: "Offline" } as const;

export function AppError({ error, reset }: { error: unknown; reset: () => void }) {
  return (
    <main className="signin">
      <div className="signin-card">
        <h1>Something went wrong</h1>
        <p className="muted">{error instanceof Error ? error.message : "Cosmo Assistant hit an unexpected problem."}</p>
        <button className="btn btn-primary btn-wide" onClick={reset}>
          Try again
        </button>
      </div>
    </main>
  );
}

function initials(name: string) {
  return (
    name
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((w) => w[0]!.toUpperCase())
      .join("") || "?"
  );
}

function Account({ collapsed }: { collapsed: boolean }) {
  const { session, signOut } = useCosmo();
  const [theme, toggleTheme] = useTheme();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (!box.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => {
      document.removeEventListener("mousedown", close);
    };
  }, [open]);
  const name = session?.user?.name ?? "Signed in";
  return (
    <div className="sidebar-account" ref={box}>
      {open && (
        <div className="account-menu" role="menu" aria-label="Account">
          <div className="account-menu-head">
            <strong>{name}</strong>
            <span className="muted small" title={apiBase()}>
              Signed in with Microsoft
            </span>
          </div>
          <button className="menu-row" role="menuitemcheckbox" aria-checked={theme === "dark"} onClick={toggleTheme}>
            {theme === "dark" ? <MoonIcon /> : <SunIcon />}
            <span>{theme === "dark" ? "Dark theme" : "Light theme"}</span>
            <span className={`switch${theme === "dark" ? " on" : ""}`} aria-hidden="true" />
          </button>
          <button className="menu-row" role="menuitem" onClick={() => void signOut()}>
            <LogOutIcon />
            <span>Sign out</span>
          </button>
        </div>
      )}
      <button className="account-trigger" aria-label="Account menu" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <span className="avatar-circle">{initials(name)}</span>
        {!collapsed && (
          <>
            <span className="account-text">
              <span className="account-name">{name}</span>
              <span className="account-sub">Signed in with Microsoft</span>
            </span>
            <MoreIcon />
          </>
        )}
      </button>
    </div>
  );
}

function Sidebar() {
  const { approvals, turns, newThread } = useCosmo();
  const navigate = useNavigate();
  const [collapsed, setCollapsed] = useState(false);
  const title = turns[0]?.message;
  return (
    <nav className={`sidebar${collapsed ? " collapsed" : ""}`} aria-label="Cosmo Assistant">
      <div className="sidebar-head">
        {!collapsed && <span className="sidebar-brand">Cosmo Assistant</span>}
        <button className="icon-btn" aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} onClick={() => setCollapsed((c) => !c)}>
          <PanelLeftIcon />
        </button>
      </div>
      <button
        className="sidebar-new-btn"
        aria-label="New chat"
        onClick={() => {
          newThread();
          void navigate({ to: "/" });
        }}
      >
        <PlusIcon />
        {!collapsed && <span>New chat</span>}
      </button>
      <Link to="/" className="side-nav" activeOptions={{ exact: true }} activeProps={{ className: "side-nav active" }}>
        <ChatIcon />
        {!collapsed && <span>Assistant</span>}
      </Link>
      <Link to="/approvals" className="side-nav" activeProps={{ className: "side-nav active" }}>
        <ApprovalIcon />
        {!collapsed && <span>Approvals</span>}
        {approvals.length > 0 && (
          <span className="side-count" aria-label={`${approvals.length} waiting`}>
            {approvals.length}
          </span>
        )}
      </Link>
      {!collapsed && (
        <div className="chat-history-scroll">
          <div className="chat-section-label">Today</div>
          {title ? (
            <Link to="/" className="chat-row active" title={title}>
              {title}
            </Link>
          ) : (
            <div className="chat-empty">No conversations yet</div>
          )}
        </div>
      )}
      <Account collapsed={collapsed} />
    </nav>
  );
}

export function Shell() {
  const { session, streamStatus, setCommandBarOpen } = useCosmo();
  const title = useRouterState({ select: (s) => (s.location.pathname.startsWith("/approvals") ? "Approvals" : "Cosmo Assistant") });
  if (session === undefined) return <div className="loading" aria-busy="true" />;
  if (!session) return <SignIn />;
  return (
    <div className="app-shell">
      <Sidebar />
      <div className="app-main">
        <header className="topbar">
          <span className="topbar-title">{title}</span>
          <span className="spacer" />
          <span className={`live-pill st-${streamStatus}`} title={`Live updates: ${STATUS_LABEL[streamStatus]}`}>
            <span className={`live-dot st-${streamStatus}`} aria-label={`Live updates ${STATUS_LABEL[streamStatus]}`} />
            {STATUS_LABEL[streamStatus]}
          </span>
          <button className="topbar-btn" onClick={() => setCommandBarOpen(true)}>
            <SearchIcon size={15} />
            Search
            <span className="kbd-hint">
              <kbd>{modKey}</kbd>
              <kbd>K</kbd>
            </span>
          </button>
        </header>
        <Outlet />
      </div>
      <CommandBar />
      <Toasts />
    </div>
  );
}

const WIDTH_KEY = "cosmo.workspace.inspectorWidth";

function SplitPane({ left, right, open }: { left: ReactNode; right: ReactNode; open: boolean }) {
  const [width, setWidth] = useState(() => Number(localStorage.getItem(WIDTH_KEY)) || 440);
  const dragging = useRef(false);
  useEffect(() => {
    localStorage.setItem(WIDTH_KEY, String(width)); // a layout preference only; never a token
  }, [width]);
  const clamp = (w: number) => Math.max(320, Math.min(window.innerWidth - 420, w));
  return (
    <div
      className="split"
      onPointerMove={(e) => dragging.current && setWidth(clamp(window.innerWidth - e.clientX))}
      onPointerUp={() => (dragging.current = false)}
      onPointerLeave={() => (dragging.current = false)}
    >
      <div className="split-left">{left}</div>
      {open && (
        <>
          <div
            className="split-handle"
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize Inspector"
            aria-valuenow={width}
            tabIndex={0}
            onPointerDown={(e) => {
              dragging.current = true;
              (e.target as HTMLElement).setPointerCapture(e.pointerId);
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowLeft") setWidth((w) => clamp(w + 24));
              if (e.key === "ArrowRight") setWidth((w) => clamp(w - 24));
            }}
          />
          <div className="split-right" style={{ width }}>
            {right}
          </div>
        </>
      )}
    </div>
  );
}

export function WorkspacePage() {
  const { selection, select } = useCosmo();
  return <SplitPane open={selection !== null} left={<Conversation />} right={<Inspector onClose={() => select(null)} />} />;
}

export function ApprovalsPage() {
  const { approvals, refreshApprovals } = useCosmo();
  const [current, setCurrent] = useState<string | null>(null);
  useEffect(() => {
    void refreshApprovals();
  }, [refreshApprovals]);
  useEffect(() => {
    if (!current && approvals[0]) setCurrent(approvals[0].approval_id);
  }, [approvals, current]);
  return (
    <div className="split">
      <section className="split-left approvals-list" aria-label="Waiting for your review">
        <div className="page-column">
        <h2>Waiting for your review</h2>
        {approvals.length === 0 ? (
          <p className="muted">No pending approvals. Nothing is waiting for your review.</p>
        ) : (
          <ul className="rows">
            {approvals.map((a) => (
              <li key={a.approval_id} className={`row selectable${a.approval_id === current ? " selected" : ""}`}>
                <button className="row-button" onClick={() => setCurrent(a.approval_id)}>
                  <span className="row-title">{a.title}</span>
                  <span className="muted small">
                    {a.target}
                    {a.expiresInS !== null ? ` · expires in ${Math.max(1, Math.round(a.expiresInS / 60))} min` : ""}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
        </div>
      </section>
      {current && (
        <aside className="split-right inspector" style={{ width: 520 }} aria-label="Inspector">
          <div className="inspector-body">
            <ApprovalReview approvalId={current} />
          </div>
        </aside>
      )}
    </div>
  );
}
