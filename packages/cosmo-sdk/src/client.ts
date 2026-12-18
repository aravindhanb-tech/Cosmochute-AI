// The typed Cosmo client: turns, the live stream, and the two-step approval of staged changes.
import type { CosmoAuth } from "./auth.js";
import { CosmoApiError } from "./errors.js";
import { SseParser } from "./sse.js";
import { STREAM_EVENTS, type CommitResult, type PendingChange, type StreamEvent, type StreamEventName, type TurnResponse } from "./types.js";
import type { ApprovalDiffBlock } from "./generated/ui_blocks.js";

export interface ClientOptions {
  baseUrl: string;
  auth?: CosmoAuth;
  fetch?: typeof fetch;
  /** local development only (backend with DEV_MOCK_AUTH=true and no sign-in): the account to act as */
  devUser?: string;
}

export interface TurnInput {
  message: string;
  /** continue a conversation; omit to start a new one (the response names the thread) */
  threadId?: string;
  toolScope?: "all" | "calendar" | "teams" | "documents" | "gitlab" | "waypoint";
  /** voice is a microphone transcript (text). Cosmo never sends audio back. */
  inputMode?: "text" | "voice";
  signal?: AbortSignal;
}

/** Proof that the person saw the change on screen and clicked: the backend refuses approvals without it. */
export interface OnScreenConfirmation {
  confirmedOnScreen: true;
}

export interface StreamHandlers {
  onEvent?: (event: StreamEvent) => void;
  onWorkflowAlert?: (event: Extract<StreamEvent, { event: "workflow_alert" }>) => void;
  onApprovalPending?: (event: Extract<StreamEvent, { event: "approval_pending" }>) => void;
  onApprovalCommitted?: (event: Extract<StreamEvent, { event: "approval_committed" }>) => void;
  onTurnProgress?: (event: Extract<StreamEvent, { event: "turn_progress" }>) => void;
  /** connection state changes: "open" after connecting, "reconnecting" with the delay before the next try */
  onStatus?: (status: "connecting" | "open" | "reconnecting" | "closed", detail?: { delayMs?: number; error?: unknown }) => void;
}

export interface StreamOptions {
  lastEventId?: string;
  /** check the notification feed for workflow alerts (default true) */
  alerts?: boolean;
  minDelayMs?: number;
  maxDelayMs?: number;
  signal?: AbortSignal;
}

export interface StreamSubscription {
  close(): void;
  /** the last event id received (what a reconnect resumes from) */
  readonly lastEventId: string | undefined;
  /** resolves when the subscription has been closed */
  readonly closed: Promise<void>;
}

const sleep = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve) => {
    const t = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => (clearTimeout(t), resolve()), { once: true });
  });

function newIdempotencyKey(): string {
  return globalThis.crypto.randomUUID();
}

export class CosmoClient {
  readonly baseUrl: string;
  private readonly auth: CosmoAuth | undefined;
  private readonly fetchFn: typeof fetch;
  private readonly devUser: string | undefined;

  constructor(opts: ClientOptions) {
    this.baseUrl = opts.baseUrl.replace(/\/+$/, "");
    this.auth = opts.auth;
    this.fetchFn = opts.fetch ?? globalThis.fetch.bind(globalThis);
    this.devUser = opts.devUser;
  }

  // ------------------------------------------------------------ transport

  private async headers(json: boolean): Promise<Record<string, string>> {
    const h: Record<string, string> = { Accept: json ? "application/json" : "text/event-stream" };
    if (json) h["Content-Type"] = "application/json";
    const token = this.auth ? await this.auth.getToken() : null;
    if (token) h["Authorization"] = `Bearer ${token}`;
    return h;
  }

  private withDevUser(path: string): string {
    if (!this.devUser) return path;
    return `${path}${path.includes("?") ? "&" : "?"}user=${encodeURIComponent(this.devUser)}`;
  }

  private async request<T>(method: "GET" | "POST", path: string, body?: Record<string, unknown>, signal?: AbortSignal): Promise<T> {
    let res: Response;
    const payload = body && this.devUser ? { user: this.devUser, ...body } : body;
    try {
      const init: RequestInit = { method, headers: await this.headers(true) };
      if (payload) init.body = JSON.stringify(payload);
      if (signal) init.signal = signal;
      res = await this.fetchFn(`${this.baseUrl}${method === "GET" ? this.withDevUser(path) : path}`, init);
    } catch (e) {
      if ((e as { name?: string })?.name === "AbortError") throw e;
      throw new CosmoApiError("Cosmo can't be reached right now. Check your connection and try again.", 0, false, e);
    }
    const data = (await res.json().catch(() => ({}))) as Record<string, unknown>;
    if (!res.ok) {
      const expired = res.status === 401 && data["session_expired"] === true;
      if (expired) await this.auth?.sessionEnded();
      throw new CosmoApiError(String(data["error"] ?? `Cosmo returned ${res.status}.`), res.status, expired, data);
    }
    return data as T;
  }

  // ------------------------------------------------------------ turns

  /** One conversational turn. Returns the typed TurnResponse (Markdown answer, ui_blocks, tool run, Sources). */
  async sendTurn(input: TurnInput): Promise<TurnResponse> {
    const message = (input.message ?? "").trim();
    if (!message) throw new CosmoApiError("Type or say something first.", 400);
    const body: Record<string, unknown> = { message, tool_scope: input.toolScope ?? "all", input_mode: input.inputMode ?? "text" };
    if (input.threadId) body["thread_id"] = input.threadId;
    return this.request<TurnResponse>("POST", "/api/turn", body, input.signal);
  }

  // ------------------------------------------------------------ live stream

  /** Subscribe to this person's live events. Reconnects with backoff and resumes from the last event id. */
  subscribeStream(handlers: StreamHandlers, opts: StreamOptions = {}): StreamSubscription {
    const ctrl = new AbortController();
    opts.signal?.addEventListener("abort", () => ctrl.abort(), { once: true });
    let lastEventId = opts.lastEventId;
    const minDelay = opts.minDelayMs ?? 1000;
    const maxDelay = opts.maxDelayMs ?? 30000;
    const dispatch = (ev: StreamEvent) => {
      handlers.onEvent?.(ev);
      if (ev.event === "workflow_alert") handlers.onWorkflowAlert?.(ev);
      else if (ev.event === "approval_pending") handlers.onApprovalPending?.(ev);
      else if (ev.event === "approval_committed") handlers.onApprovalCommitted?.(ev);
      else if (ev.event === "turn_progress") handlers.onTurnProgress?.(ev);
    };

    const loop = async () => {
      let delay = minDelay;
      while (!ctrl.signal.aborted) {
        handlers.onStatus?.("connecting");
        let serverRetry: number | undefined;
        try {
          const headers = await this.headers(false);
          if (lastEventId) headers["Last-Event-ID"] = lastEventId;
          const q = new URLSearchParams();
          if (opts.alerts === false) q.set("alerts", "0");
          const path = this.withDevUser(`/api/stream${q.size ? `?${q}` : ""}`);
          const res = await this.fetchFn(`${this.baseUrl}${path}`, { headers, signal: ctrl.signal });
          if (res.status === 401 || res.status === 403) {
            const data = (await res.json().catch(() => ({}))) as Record<string, unknown>;
            if (res.status === 401 && data["session_expired"] === true) await this.auth?.sessionEnded();
            throw new CosmoApiError(String(data["error"] ?? "Sign in to Cosmo to see live updates."), res.status, res.status === 401, data);
          }
          if (!res.ok || !res.body) throw new CosmoApiError(`Live updates are unavailable (${res.status}).`, res.status);
          handlers.onStatus?.("open");
          delay = minDelay;
          const parser = new SseParser();
          const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
          for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            for (const msg of parser.push(value)) {
              if (msg.id) lastEventId = msg.id;
              if (!(STREAM_EVENTS as readonly string[]).includes(msg.event)) continue;
              try {
                const ev = JSON.parse(msg.data) as StreamEvent;
                if (ev.event === (msg.event as StreamEventName)) dispatch(ev);
              } catch {
                /* a malformed event is skipped, never fatal */
              }
            }
            serverRetry = parser.retryMs;
          }
        } catch (e) {
          if (ctrl.signal.aborted) break;
          if (e instanceof CosmoApiError && (e.status === 401 || e.status === 403)) {
            handlers.onStatus?.("closed", { error: e });
            ctrl.abort();
            break;
          }
          handlers.onStatus?.("reconnecting", { delayMs: delay, error: e });
        }
        if (ctrl.signal.aborted) break;
        const wait = Math.min(maxDelay, Math.max(serverRetry ?? 0, delay)) * (0.8 + Math.random() * 0.4);
        handlers.onStatus?.("reconnecting", { delayMs: Math.round(wait) });
        await sleep(wait, ctrl.signal);
        delay = Math.min(maxDelay, delay * 2);
      }
      handlers.onStatus?.("closed");
    };
    const closed = loop();
    return {
      close: () => ctrl.abort(),
      get lastEventId() {
        return lastEventId;
      },
      closed,
    };
  }

  // ------------------------------------------------------------ approvals (Inspect Diff -> Approve & Commit)

  private static change(a: Record<string, unknown>): PendingChange {
    const tool = String(a["tool"] ?? "");
    const summary = Array.isArray(a["summary"])
      ? (a["summary"] as unknown[]).filter((x): x is [unknown, unknown] => Array.isArray(x) && x.length === 2).map(([k, v]) => [String(k), String(v)])
      : [];
    return {
      type: "approval_diff",
      approval_id: String(a["approval_id"] ?? ""),
      title: String(a["title"] ?? tool),
      tool,
      app: "",
      target: String(a["target"] ?? ""),
      status: String(a["status"] ?? "staged"),
      summary,
      warnings: Array.isArray(a["warnings"]) ? (a["warnings"] as unknown[]).map(String) : [],
      idempotency_key: String(a["idem_key"] ?? ""),
      diff: String(a["diff"] ?? ""),
      diff_hash: String(a["diff_hash"] ?? ""),
      steps: ["Inspect Diff", "Approve & Commit"],
      createdAt: typeof a["created_at"] === "number" ? (a["created_at"] as number) : null,
      expiresInS: typeof a["expires_in"] === "number" ? (a["expires_in"] as number) : null,
    };
  }

  /** Changes waiting for this person's review, newest first. */
  async listApprovals(): Promise<PendingChange[]> {
    const rows = await this.request<unknown>("GET", "/api/aios/approvals");
    return (Array.isArray(rows) ? rows : []).map((r) => CosmoClient.change(r as Record<string, unknown>));
  }

  /** Step 1, Inspect Diff: the exact change and its hash (recorded on the server as reviewed). */
  async inspectApproval(approvalId: string, confirm: OnScreenConfirmation): Promise<ApprovalDiffBlock> {
    if (confirm?.confirmedOnScreen !== true) throw new CosmoApiError("Open the change on screen to review it.", 400);
    const a = await this.request<Record<string, unknown>>("POST", "/api/aios/approvals/inspect", {
      approval_id: approvalId,
      confirmed_on_screen: true,
      via: "review_card",
    });
    const { createdAt: _c, expiresInS: _e, ...block } = CosmoClient.change(a);
    return block;
  }

  /**
   * Step 2, Approve & Commit. Idempotent: the same `idempotencyKey` commits at most once, so a retry after a lost
   * response never makes the change twice. `diffHash` is the hash from `inspectApproval` (the diff the person saw).
   */
  async commitApproval(
    checkpointId: string,
    idempotencyKey: string,
    opts: OnScreenConfirmation & { diffHash: string; retries?: number },
  ): Promise<CommitResult> {
    if (opts?.confirmedOnScreen !== true) throw new CosmoApiError("Approve the change on screen first.", 400);
    if (!idempotencyKey) throw new CosmoApiError("Missing the approval's idempotency key.", 400);
    const body = {
      approval_id: checkpointId,
      idem_key: idempotencyKey,
      diff_hash: opts.diffHash,
      confirmed_on_screen: true,
      via: "review_card",
    };
    const tries = Math.max(1, (opts.retries ?? 3) + 1);
    let last: unknown;
    for (let i = 0; i < tries; i++) {
      try {
        const out = await this.request<Record<string, unknown>>("POST", "/api/aios/approvals/approve", body);
        return {
          approvalId: String(out["approval_id"] ?? checkpointId),
          status: String(out["status"] ?? ""),
          deduplicated: out["deduplicated"] === true,
          result: out["result"],
        };
      } catch (e) {
        last = e;
        if (!(e instanceof CosmoApiError) || !e.transient || i === tries - 1) throw e;
        await sleep(250 * 2 ** i);
      }
    }
    throw last;
  }

  /** Dismiss a staged change (nothing is sent). */
  async rejectApproval(approvalId: string): Promise<{ status: string }> {
    const out = await this.request<Record<string, unknown>>("POST", "/api/aios/approvals/reject", { approval_id: approvalId });
    return { status: String(out["status"] ?? "") };
  }

  // ------------------------------------------------------------ voice (microphone input only; Cosmo never speaks)

  /** How speech is turned into text: "browser" (the browser's own recognition) or a server engine. */
  async voiceConfig(): Promise<{ stt: "browser" | "faster_whisper" | "openai" | string }> {
    const c = await this.request<Record<string, unknown>>("GET", "/api/aios/voice/config");
    return { stt: String(c["stt"] ?? "browser") };
  }

  /** Transcribe a microphone recording (base64, no data: prefix). Returns the text, or why voice is unavailable. */
  async transcribe(audioBase64: string, mime = "audio/webm"): Promise<{ available: true; text: string } | { available: false; reason: string }> {
    const t = await this.request<Record<string, unknown>>("POST", "/api/aios/voice/transcribe", { audio: audioBase64, mime });
    return t["available"] === true
      ? { available: true, text: String(t["text"] ?? "").trim() }
      : { available: false, reason: String(t["reason"] ?? "Voice input isn't set up on this Cosmo server.") };
  }

  /** A fresh idempotency key, for clients that stage their own operations. */
  static idempotencyKey(): string {
    return newIdempotencyKey();
  }
}
