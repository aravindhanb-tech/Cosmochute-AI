// Sign-in for every Cosmo client, with Microsoft Entra ID and PKCE (S256). Two ways in:
//
//  * Backend sign-in (web workspace): the browser goes to `${baseUrl}/api/auth/microsoft/login`; the backend runs the
//    Entra authorization-code flow with PKCE, keeps the Microsoft tokens sealed server-side, and redirects back with a
//    one-time `ms_code`. `completeBackendSignIn()` swaps it for a Cosmo session token. No Microsoft token reaches the
//    client.
//  * Direct PKCE (desktop shell, CLI): a public-client authorization-code flow against Entra itself; the access token for
//    the Cosmo API is sent as the Bearer token (the backend verifies it against the tenant's signing keys).
//
// Tokens live only in the TokenStore you pass: memory by default, sessionStorage in a browser tab, the OS keychain in the
// desktop shell. Nothing is ever written to localStorage or to disk in plain text by this module.
import { CosmoAuthError } from "./errors.js";
import { createPkcePair, randomString } from "./pkce.js";

export interface Session {
  kind: "cosmo" | "entra";
  token: string;
  /** epoch seconds */
  expiresAt: number;
  refreshToken?: string;
  user?: { user_id: string; name?: string; email?: string; role?: string } | undefined;
}

export interface TokenStore {
  get(): Promise<Session | null>;
  set(session: Session): Promise<void>;
  clear(): Promise<void>;
}

/** Keeps the session in memory only (lost on reload). */
export function memoryStore(): TokenStore {
  let s: Session | null = null;
  return {
    get: async () => s,
    set: async (v) => {
      s = v;
    },
    clear: async () => {
      s = null;
    },
  };
}

/** Keeps the session in this browser tab's sessionStorage (cleared when the tab closes). */
export function sessionStorageStore(key = "cosmo.session"): TokenStore {
  const ss = (): Storage => {
    if (typeof sessionStorage === "undefined") throw new Error("sessionStorage is not available here.");
    return sessionStorage;
  };
  return {
    get: async () => {
      const raw = ss().getItem(key);
      try {
        return raw ? (JSON.parse(raw) as Session) : null;
      } catch {
        return null;
      }
    },
    set: async (v) => ss().setItem(key, JSON.stringify(v)),
    clear: async () => ss().removeItem(key),
  };
}

export interface EntraConfig {
  tenantId: string;
  clientId: string;
  redirectUri: string;
  /** scopes for the Cosmo API, e.g. ["api://<cosmo-api-client-id>/access_as_user"]; openid/profile/offline_access are added */
  scopes: string[];
  authority?: string;
}

/** Where the in-flight PKCE verifier and state are kept between the redirect and the callback. */
export interface PendingStore {
  put(state: string, value: { verifier: string; nonce: string; createdAt: number }): Promise<void>;
  take(state: string): Promise<{ verifier: string; nonce: string; createdAt: number } | null>;
}

export function memoryPendingStore(): PendingStore {
  const m = new Map<string, { verifier: string; nonce: string; createdAt: number }>();
  return {
    put: async (k, v) => void m.set(k, v),
    take: async (k) => {
      const v = m.get(k) ?? null;
      m.delete(k);
      return v;
    },
  };
}

export interface AuthOptions {
  baseUrl: string;
  store?: TokenStore;
  entra?: EntraConfig;
  pending?: PendingStore;
  fetch?: typeof fetch;
  /** refresh an Entra token this many seconds before it expires */
  refreshSkewS?: number;
}

type Listener = (session: Session | null) => void;
const PENDING_TTL_MS = 10 * 60 * 1000;

function decodeCosmoExp(token: string): number {
  // Cosmo session tokens are "<base64url(json)>.<hmac>"; only `exp` is read here (the server verifies the signature)
  try {
    const b64 = token.split(".")[0]!.replace(/-/g, "+").replace(/_/g, "/");
    const json = JSON.parse(atob(b64 + "=".repeat((4 - (b64.length % 4)) % 4))) as { exp?: number };
    return typeof json.exp === "number" ? json.exp : 0;
  } catch {
    return 0;
  }
}

export class CosmoAuth {
  readonly baseUrl: string;
  private readonly store: TokenStore;
  private readonly pending: PendingStore;
  private readonly fetchFn: typeof fetch;
  private readonly listeners = new Set<Listener>();
  private readonly entra: EntraConfig | undefined;
  private readonly skew: number;
  private current: Session | null | undefined;
  private refreshing: Promise<Session | null> | null = null;
  private loading: Promise<Session | null> | null = null;

  constructor(opts: AuthOptions) {
    this.baseUrl = opts.baseUrl.replace(/\/+$/, "");
    this.store = opts.store ?? memoryStore();
    this.pending = opts.pending ?? memoryPendingStore();
    this.fetchFn = opts.fetch ?? globalThis.fetch.bind(globalThis);
    this.entra = opts.entra;
    this.skew = opts.refreshSkewS ?? 120;
  }

  // ------------------------------------------------------------ hooks

  /** Called with the new session on sign-in, refresh and sign-out. Returns an unsubscribe function. */
  onChange(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** The session as last loaded (undefined until `session()` has been read once). */
  snapshot(): Session | null | undefined {
    return this.current;
  }

  private async save(s: Session | null): Promise<Session | null> {
    if (s) await this.store.set(s);
    else await this.store.clear();
    this.current = s;
    for (const l of this.listeners) l(s);
    return s;
  }

  async session(): Promise<Session | null> {
    if (this.current === undefined) {
      this.loading ??= this.store.get().then((s) => {
        if (this.current === undefined) {
          this.current = s;
          for (const l of this.listeners) l(s); // the first load is a change too (signed in or not)
        }
        return this.current ?? null;
      });
      return this.loading;
    }
    return this.current;
  }

  /** A token that is valid now (refreshing an Entra token when it is about to expire), or null when signed out. */
  async getToken(): Promise<string | null> {
    const s = await this.session();
    if (!s) return null;
    const now = Date.now() / 1000;
    if (s.expiresAt && s.expiresAt - now <= this.skew) {
      if (s.kind === "entra" && s.refreshToken) {
        const r = await this.refresh();
        return r?.token ?? null;
      }
      if (s.expiresAt <= now) {
        await this.save(null);
        return null;
      }
    }
    return s.token;
  }

  /** The backend says the session has ended (401): forget it so the app shows sign-in. */
  async sessionEnded(): Promise<void> {
    await this.save(null);
  }

  // ------------------------------------------------------------ backend sign-in (web)

  /**
   * Where to send the browser to sign in with Microsoft through the Cosmo backend. `returnTo` (this app's URL) is honoured
   * only when its origin is on the backend's allowlist (COSMO_APP_ORIGINS); otherwise sign-in returns to the main UI.
   */
  backendSignInUrl(returnTo?: string): string {
    const base = `${this.baseUrl}/api/auth/microsoft/login`;
    return returnTo ? `${base}?return_to=${encodeURIComponent(returnTo)}` : base;
  }

  /** Finish backend sign-in with the one-time `ms_code` (or the whole redirect URL that carries it). */
  async completeBackendSignIn(msCodeOrUrl: string): Promise<Session> {
    let code = msCodeOrUrl;
    if (/^https?:\/\//i.test(msCodeOrUrl) || msCodeOrUrl.includes("ms_code=")) {
      const u = new URL(msCodeOrUrl, "http://localhost");
      code = u.searchParams.get("ms_code") ?? "";
    }
    if (!code) throw new CosmoAuthError("The sign-in link has no code. Please sign in again.");
    const res = await this.fetchFn(`${this.baseUrl}/api/auth/microsoft/exchange`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ms_code: code }),
    });
    const body = (await res.json().catch(() => ({}))) as { token?: string; user?: Session["user"]; error?: string };
    if (!res.ok || !body.token) throw new CosmoAuthError(body.error || "Microsoft sign-in could not be completed. Please sign in again.");
    const s = await this.save({ kind: "cosmo", token: body.token, expiresAt: decodeCosmoExp(body.token), user: body.user });
    return s!;
  }

  // ------------------------------------------------------------ direct PKCE (desktop / CLI)

  private authority(): string {
    if (!this.entra) throw new CosmoAuthError("Microsoft sign-in is not configured for this app.");
    return (this.entra.authority ?? `https://login.microsoftonline.com/${encodeURIComponent(this.entra.tenantId)}`).replace(/\/+$/, "");
  }

  private scopes(): string {
    return Array.from(new Set(["openid", "profile", "offline_access", ...(this.entra?.scopes ?? [])])).join(" ");
  }

  /** Start Microsoft sign-in: returns the Entra authorize URL to open (S256 PKCE, state and nonce kept until the callback). */
  async beginEntraSignIn(extra: { loginHint?: string; prompt?: "select_account" | "login" | "consent" | "none" } = {}): Promise<{ url: string; state: string }> {
    const cfg = this.entra;
    if (!cfg) throw new CosmoAuthError("Microsoft sign-in is not configured for this app.");
    const pkce = await createPkcePair();
    const state = randomString(43);
    const nonce = randomString(43);
    await this.pending.put(state, { verifier: pkce.verifier, nonce, createdAt: Date.now() });
    const q = new URLSearchParams({
      client_id: cfg.clientId,
      response_type: "code",
      redirect_uri: cfg.redirectUri,
      response_mode: "query",
      scope: this.scopes(),
      state,
      nonce,
      code_challenge: pkce.challenge,
      code_challenge_method: "S256",
    });
    if (extra.loginHint) q.set("login_hint", extra.loginHint);
    if (extra.prompt) q.set("prompt", extra.prompt);
    return { url: `${this.authority()}/oauth2/v2.0/authorize?${q.toString()}`, state };
  }

  /** Finish Microsoft sign-in from the redirect URL Entra sent back. */
  async completeEntraSignIn(redirectUrl: string): Promise<Session> {
    const cfg = this.entra;
    if (!cfg) throw new CosmoAuthError("Microsoft sign-in is not configured for this app.");
    const u = new URL(redirectUrl);
    const err = u.searchParams.get("error");
    if (err) throw new CosmoAuthError(u.searchParams.get("error_description") || `Microsoft sign-in failed (${err}).`);
    const state = u.searchParams.get("state") ?? "";
    const code = u.searchParams.get("code") ?? "";
    const p = state ? await this.pending.take(state) : null;
    if (!p || Date.now() - p.createdAt > PENDING_TTL_MS) throw new CosmoAuthError("This sign-in has expired or was not started here. Please sign in again.");
    if (!code) throw new CosmoAuthError("Microsoft did not return a sign-in code. Please sign in again.");
    return this.tokenRequest({
      grant_type: "authorization_code",
      code,
      redirect_uri: cfg.redirectUri,
      code_verifier: p.verifier,
    });
  }

  /** Refresh an Entra session (single flight: concurrent callers share one request). */
  refresh(): Promise<Session | null> {
    this.refreshing ??= (async () => {
      try {
        const s = await this.session();
        if (!s || s.kind !== "entra" || !s.refreshToken) return null;
        return await this.tokenRequest({ grant_type: "refresh_token", refresh_token: s.refreshToken });
      } catch {
        return await this.save(null);
      } finally {
        this.refreshing = null;
      }
    })();
    return this.refreshing;
  }

  private async tokenRequest(params: Record<string, string>): Promise<Session> {
    const cfg = this.entra!;
    const res = await this.fetchFn(`${this.authority()}/oauth2/v2.0/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ client_id: cfg.clientId, scope: this.scopes(), ...params }).toString(),
    });
    const body = (await res.json().catch(() => ({}))) as {
      access_token?: string;
      refresh_token?: string;
      expires_in?: number;
      error?: string;
      error_description?: string;
    };
    if (!res.ok || !body.access_token) {
      throw new CosmoAuthError(body.error_description?.split("\r\n")[0] || `Microsoft sign-in failed (${body.error ?? res.status}).`);
    }
    const prev = await this.session();
    const s: Session = {
      kind: "entra",
      token: body.access_token,
      expiresAt: Math.floor(Date.now() / 1000) + Number(body.expires_in ?? 3600),
      user: prev?.user,
    };
    const rt = body.refresh_token ?? prev?.refreshToken;
    if (rt) s.refreshToken = rt;
    return (await this.save(s))!;
  }

  // ------------------------------------------------------------ sign-out

  async signOut(): Promise<void> {
    const s = await this.session();
    if (s?.kind === "cosmo") {
      await this.fetchFn(`${this.baseUrl}/api/auth/microsoft/signout`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${s.token}` },
        body: "{}",
      }).catch(() => undefined);
    }
    await this.save(null);
  }
}
