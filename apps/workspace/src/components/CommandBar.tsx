// Ctrl/Cmd+K in the window, Alt+Space anywhere (desktop). Type to ask, or pick an action.
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import { enableNotifications, modKey } from "../lib/platform";
import { useCosmo } from "../lib/store";

interface Action {
  id: string;
  label: string;
  hint?: string;
  run: () => void;
}

export function CommandBar() {
  const { commandBarOpen: open, setCommandBarOpen: setOpen, send, newThread, signOut, approvals, select } = useCosmo();
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen(!open);
      } else if (e.key === "Escape" && open) setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, setOpen]);

  useEffect(() => {
    if (open) {
      setQ("");
      setActive(0);
      setTimeout(() => input.current?.focus(), 0);
    }
  }, [open]);

  const actions = useMemo<Action[]>(() => {
    const go = (to: "/" | "/approvals") => () => void navigate({ to });
    const ask = (m: string) => () => {
      void navigate({ to: "/" });
      void send(m);
    };
    return [
      { id: "brief", label: "Today's brief and pending approvals", run: ask("Summarize today's brief and pending approvals") },
      { id: "approvals", label: `Open approvals${approvals.length ? ` (${approvals.length})` : ""}`, run: go("/approvals") },
      ...approvals.slice(0, 5).map((a) => ({
        id: `review-${a.approval_id}`,
        label: `Review: ${a.title}`,
        hint: "approval",
        run: () => {
          void navigate({ to: "/" });
          select({ kind: "approval", approvalId: a.approval_id });
        },
      })),
      { id: "teams", label: "Recent Teams messages", run: ask("Show my recent Teams messages") },
      { id: "mrs", label: "Open GitLab merge requests", run: ask("List open GitLab merge requests") },
      { id: "waypoint", label: "Recent WayPoint changes", run: ask("What changed recently in WayPoint?") },
      { id: "new", label: "New conversation", run: () => (newThread(), void navigate({ to: "/" })) },
      { id: "notify", label: "Turn on notifications", run: () => void enableNotifications() },
      { id: "signout", label: "Sign out", run: () => void signOut() },
    ];
  }, [approvals, navigate, newThread, select, send, signOut]);

  const shown = useMemo(() => {
    const s = q.trim().toLowerCase();
    const list = s ? actions.filter((a) => a.label.toLowerCase().includes(s)) : actions;
    return q.trim() ? [{ id: "ask", label: `Ask Cosmo: “${q.trim()}”`, hint: "Enter", run: () => (void navigate({ to: "/" }), void send(q.trim())) }, ...list] : list;
  }, [actions, q, navigate, send]);

  if (!open) return null;
  const run = (a: Action | undefined) => {
    if (!a) return;
    setOpen(false);
    a.run();
  };
  return (
    <div className="cmdbar-backdrop" onMouseDown={() => setOpen(false)}>
      <div className="cmdbar" role="dialog" aria-modal="true" aria-label="Command bar" onMouseDown={(e) => e.stopPropagation()}>
        <input
          ref={input}
          role="combobox"
          aria-expanded="true"
          aria-controls="cmdbar-list"
          aria-activedescendant={shown[active] ? `cmd-${shown[active]!.id}` : undefined}
          placeholder="Ask Cosmo or type a command…"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setActive(0);
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") (e.preventDefault(), setActive((i) => Math.min(shown.length - 1, i + 1)));
            else if (e.key === "ArrowUp") (e.preventDefault(), setActive((i) => Math.max(0, i - 1)));
            else if (e.key === "Enter") (e.preventDefault(), run(shown[active]));
          }}
        />
        <ul id="cmdbar-list" role="listbox" aria-label="Commands">
          {shown.map((a, i) => (
            <li
              key={a.id}
              id={`cmd-${a.id}`}
              role="option"
              aria-selected={i === active}
              className={i === active ? "active" : ""}
              onMouseEnter={() => setActive(i)}
              onClick={() => run(a)}
            >
              <span>{a.label}</span>
              {a.hint && <kbd>{a.hint}</kbd>}
            </li>
          ))}
        </ul>
        <footer className="muted small">
          <kbd>{modKey}</kbd>+<kbd>K</kbd> here · <kbd>Alt</kbd>+<kbd>Space</kbd> anywhere in the desktop app · <kbd>Esc</kbd> to close
        </footer>
      </div>
    </div>
  );
}
