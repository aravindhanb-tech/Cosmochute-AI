// App state: the session, the conversation, the inspector selection, approvals and live updates.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  CosmoApiError,
  CosmoAuth,
  CosmoClient,
  type ApprovalDiffBlock,
  type PendingChange,
  type Session,
  type StreamEvent,
  type TurnResponse,
  type UIBlock,
} from "@cosmo/sdk";
import { useCosmoSession, useCosmoStream } from "@cosmo/sdk/react";
import { apiBase, notify, registerGlobalCommandBar, tokenStore } from "./platform";

export interface Turn {
  id: string;
  message: string;
  via: "text" | "voice";
  state: "running" | "done" | "error";
  response?: TurnResponse;
  error?: string;
}

export type Selection = { kind: "block"; turnId: string; index: number } | { kind: "approval"; approvalId: string } | null;

export interface Toast {
  id: string;
  title: string;
  detail: string;
  tone: "info" | "attention" | "ok";
}

interface Ctx {
  auth: CosmoAuth;
  client: CosmoClient;
  session: Session | null | undefined;
  signInError: string;
  turns: Turn[];
  busy: boolean;
  send: (message: string, via?: "text" | "voice") => Promise<void>;
  newThread: () => void;
  selection: Selection;
  select: (s: Selection) => void;
  selectedBlock: UIBlock | null;
  approvals: PendingChange[];
  refreshApprovals: () => Promise<void>;
  approvalBlock: (approvalId: string) => ApprovalDiffBlock | null;
  streamStatus: "connecting" | "open" | "reconnecting" | "closed";
  toasts: Toast[];
  dismissToast: (id: string) => void;
  commandBarOpen: boolean;
  setCommandBarOpen: (open: boolean) => void;
  signOut: () => Promise<void>;
}

const C = createContext<Ctx | null>(null);

export function useCosmo(): Ctx {
  const c = useContext(C);
  if (!c) throw new Error("useCosmo outside <CosmoProvider>");
  return c;
}

const base = apiBase();
const auth = new CosmoAuth({ baseUrl: base, store: tokenStore() });
const client = new CosmoClient({ baseUrl: base, auth });
let uid = 0;
const nextId = (p: string) => `${p}-${Date.now().toString(36)}-${(uid++).toString(36)}`;

function message(e: unknown): string {
  if (e instanceof CosmoApiError) return e.message;
  if (e instanceof Error && e.name !== "AbortError") return e.message;
  return "Something went wrong. Please try again.";
}

export function CosmoProvider({ children }: { children: ReactNode }) {
  const session = useCosmoSession(auth);
  const [signInError, setSignInError] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [threadId, setThreadId] = useState<string | undefined>();
  const [selection, select] = useState<Selection>(null);
  const [approvals, setApprovals] = useState<PendingChange[]>([]);
  const [streamStatus, setStreamStatus] = useState<Ctx["streamStatus"]>("closed");
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [commandBarOpen, setCommandBarOpen] = useState(false);
  const threadRef = useRef(threadId);
  threadRef.current = threadId;

  // Finish Microsoft sign-in when the backend sends the browser back with a one-time code.
  useEffect(() => {
    const url = new URL(window.location.href);
    const code = url.searchParams.get("ms_code");
    const err = url.searchParams.get("ms_error");
    if (!code && !err) return;
    url.searchParams.delete("ms_code");
    url.searchParams.delete("ms_error");
    window.history.replaceState(null, "", url.pathname + (url.search || "") + url.hash);
    if (err) setSignInError(err);
    else auth.completeBackendSignIn(code!).then(() => setSignInError(""), (e) => setSignInError(message(e)));
  }, []);

  const toast = useCallback((t: Omit<Toast, "id">) => {
    const id = nextId("toast");
    setToasts((xs) => [...xs.slice(-3), { ...t, id }]);
    setTimeout(() => setToasts((xs) => xs.filter((x) => x.id !== id)), 8000);
  }, []);

  const refreshApprovals = useCallback(async () => {
    try {
      setApprovals(await client.listApprovals());
    } catch {
      /* shown as empty; the next event refreshes */
    }
  }, []);

  useEffect(() => {
    if (session) void refreshApprovals();
    else {
      setApprovals([]);
      setTurns([]);
      setThreadId(undefined);
      select(null);
    }
  }, [session, refreshApprovals]);

  const onEvent = useCallback(
    (e: StreamEvent) => {
      if (e.event === "approval_pending") {
        void refreshApprovals();
        toast({ title: "Waiting for your review", detail: e.title, tone: "attention" });
        void notify("Cosmo: waiting for your review", e.title);
      } else if (e.event === "approval_committed") {
        void refreshApprovals();
        const done = e.status === "committed";
        toast({ title: done ? "Change made" : e.status === "rejected" ? "Change dismissed" : "Change failed", detail: e.title, tone: done ? "ok" : "info" });
      } else if (e.event === "workflow_alert") {
        toast({ title: e.title, detail: e.detail, tone: e.urgent ? "attention" : "info" });
        void notify(`Cosmo: ${e.app}`, e.title);
      }
    },
    [refreshApprovals, toast],
  );
  useCosmoStream(session ? client : null, { onEvent, onStatus: (s) => setStreamStatus(s) });

  useEffect(() => {
    let off = () => undefined as void;
    void registerGlobalCommandBar(() => setCommandBarOpen(true)).then((f) => (off = f));
    return () => off();
  }, []);

  const send = useCallback(async (text: string, via: "text" | "voice" = "text") => {
    const msg = text.trim();
    if (!msg) return;
    const id = nextId("turn");
    setTurns((ts) => [...ts, { id, message: msg, via, state: "running" }]);
    try {
      const input: Parameters<CosmoClient["sendTurn"]>[0] = { message: msg, inputMode: via };
      if (threadRef.current) input.threadId = threadRef.current;
      const r = await client.sendTurn(input);
      setThreadId(r.thread_id);
      setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, state: "done", response: r } : t)));
      if (r.pending_approval) void refreshApprovals();
    } catch (e) {
      setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, state: "error", error: message(e) } : t)));
    }
  }, [refreshApprovals]);

  const value = useMemo<Ctx>(() => {
    const selectedBlock =
      selection?.kind === "block" ? (turns.find((t) => t.id === selection.turnId)?.response?.ui_blocks[selection.index] ?? null) : null;
    const approvalBlock = (approvalId: string): ApprovalDiffBlock | null => {
      for (const t of [...turns].reverse())
        for (const b of t.response?.ui_blocks ?? []) if (b.type === "approval_diff" && b.approval_id === approvalId) return b;
      const a = approvals.find((x) => x.approval_id === approvalId);
      if (!a) return null;
      const { createdAt: _c, expiresInS: _e, ...block } = a;
      return block;
    };
    return {
      auth,
      client,
      session,
      signInError,
      turns,
      busy: turns.some((t) => t.state === "running"),
      send,
      newThread: () => {
        setTurns([]);
        setThreadId(undefined);
        select(null);
      },
      selection,
      select,
      selectedBlock,
      approvals,
      refreshApprovals,
      approvalBlock,
      streamStatus,
      toasts,
      dismissToast: (id) => setToasts((xs) => xs.filter((x) => x.id !== id)),
      commandBarOpen,
      setCommandBarOpen,
      signOut: () => auth.signOut(),
    };
  }, [session, signInError, turns, send, selection, approvals, refreshApprovals, streamStatus, toasts, commandBarOpen]);

  return <C.Provider value={value}>{children}</C.Provider>;
}
