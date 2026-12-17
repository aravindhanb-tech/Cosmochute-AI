import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, Outlet } from "@tanstack/react-router";
import { apiBase, isDesktop, modKey } from "../lib/platform";
import { useCosmo } from "../lib/store";
import { CommandBar } from "./CommandBar";
import { Conversation } from "./Conversation";
import { ApprovalReview, Inspector } from "./Inspector";

function SignIn() {
  const { auth, signInError, session } = useCosmo();
  const returnTo = window.location.origin + window.location.pathname;
  return (
    <main className="signin">
      <div className="signin-card">
        <h1>Cosmo Workspace</h1>
        <p className="muted">Sign in with your Microsoft work account. Cosmo only sees what your account can see.</p>
        {signInError && (
          <p className="error" role="alert">
            {signInError}
          </p>
        )}
        <a className="btn btn-primary btn-wide" href={auth.backendSignInUrl(returnTo)} aria-disabled={session === undefined}>
          Sign in with Microsoft
        </a>
        <p className="muted small">{isDesktop ? "Your session is kept in this computer's keychain." : "Your session lasts until you close this tab."}</p>
      </div>
    </main>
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
          <button className="btn btn-icon btn-quiet" aria-label="Dismiss notification" onClick={() => dismissToast(t.id)}>
            ×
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
        <p className="muted">{error instanceof Error ? error.message : "The workspace hit an unexpected problem."}</p>
        <button className="btn btn-primary btn-wide" onClick={reset}>
          Try again
        </button>
      </div>
    </main>
  );
}

export function Shell() {
  const { session, approvals, streamStatus, setCommandBarOpen, signOut } = useCosmo();
  if (session === undefined) return <div className="loading" aria-busy="true" />;
  if (!session) return <SignIn />;
  return (
    <div className="app">
      <header className="topbar">
        <Link to="/" className="brand">
          Cosmo
        </Link>
        <nav>
          <Link to="/" activeOptions={{ exact: true }} activeProps={{ className: "active" }}>
            Workspace
          </Link>
          <Link to="/approvals" activeProps={{ className: "active" }}>
            Approvals
            {approvals.length > 0 && (
              <span className="badge" aria-label={`${approvals.length} waiting`}>
                {approvals.length}
              </span>
            )}
          </Link>
        </nav>
        <button className="btn btn-quiet cmd-hint" onClick={() => setCommandBarOpen(true)}>
          Search or ask… <kbd>{modKey}</kbd>
          <kbd>K</kbd>
        </button>
        <span className={`live-dot st-${streamStatus}`} title={`Live updates: ${STATUS_LABEL[streamStatus]}`} aria-label={`Live updates ${STATUS_LABEL[streamStatus]}`} />
        <span className="who" title={apiBase()}>
          {session.user?.name ?? "Signed in"}
        </span>
        <button className="btn btn-quiet btn-small" onClick={() => void signOut()}>
          Sign out
        </button>
      </header>
      <Outlet />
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
