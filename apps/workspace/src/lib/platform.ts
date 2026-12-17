// What differs between the Tauri desktop shell and a plain browser tab. Everything else is shared.
import { sessionStorageStore, type Session, type TokenStore } from "@cosmo/sdk";

export const isDesktop = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

/** The local Cosmo backend, as started by run.ps1 or docker compose. */
const LOCAL_BACKEND = "http://127.0.0.1:8010";

/**
 * The Cosmo API. VITE_COSMO_API_URL when the build sets it. Otherwise: in a browser tab, the same origin (the Vite
 * dev proxy or a reverse proxy); in the desktop app, the same origin while `tauri dev` serves it from Vite, and the
 * local backend in a packaged build (whose own origin, tauri.localhost, serves no API).
 */
export function apiBase(): string {
  const configured = (import.meta.env.VITE_COSMO_API_URL as string | undefined)?.trim();
  if (configured) return configured.replace(/\/+$/, "");
  if (isDesktop && !window.location.origin.startsWith("http://127.0.0.1") && !window.location.origin.startsWith("http://localhost"))
    return LOCAL_BACKEND;
  return window.location.origin;
}

/** Desktop: the OS keychain (Windows Credential Manager / macOS Keychain / Secret Service). Browser: this tab only. */
export function tokenStore(): TokenStore {
  if (!isDesktop) return sessionStorageStore("cosmo.workspace.session");
  const call = async <T,>(cmd: string, args?: Record<string, unknown>): Promise<T> => {
    const { invoke } = await import("@tauri-apps/api/core");
    return invoke<T>(cmd, args);
  };
  return {
    get: async () => {
      const raw = await call<string | null>("keychain_get");
      try {
        return raw ? (JSON.parse(raw) as Session) : null;
      } catch {
        return null;
      }
    },
    set: async (s) => call<void>("keychain_set", { secret: JSON.stringify(s) }),
    clear: async () => call<void>("keychain_delete"),
  };
}

let browserAsked = false;

/** Ask once (on a click) for permission to show notifications. */
export async function enableNotifications(): Promise<boolean> {
  if (isDesktop) {
    const n = await import("@tauri-apps/plugin-notification");
    if (await n.isPermissionGranted()) return true;
    return (await n.requestPermission()) === "granted";
  }
  if (typeof Notification === "undefined") return false;
  if (Notification.permission === "granted") return true;
  if (browserAsked || Notification.permission === "denied") return false;
  browserAsked = true;
  return (await Notification.requestPermission()) === "granted";
}

export function notificationsAllowed(): boolean {
  if (isDesktop) return true; // checked by the plugin when sending
  return typeof Notification !== "undefined" && Notification.permission === "granted";
}

/** An OS notification (desktop) or a browser notification (when allowed). Silent: Cosmo never plays sound. */
export async function notify(title: string, body: string): Promise<void> {
  try {
    if (isDesktop) {
      const n = await import("@tauri-apps/plugin-notification");
      if (await n.isPermissionGranted()) n.sendNotification({ title, body, silent: true } as Parameters<typeof n.sendNotification>[0]);
      return;
    }
    if (notificationsAllowed() && document.visibilityState !== "visible") new Notification(title, { body, silent: true, tag: title });
  } catch {
    /* notifications are best effort; the in-app toast always shows */
  }
}

/** Desktop only: Alt+Space anywhere in the OS brings Cosmo forward and opens the command bar. */
export async function registerGlobalCommandBar(open: () => void): Promise<() => void> {
  if (!isDesktop) return () => undefined;
  const gs = await import("@tauri-apps/plugin-global-shortcut");
  const { getCurrentWindow } = await import("@tauri-apps/api/window");
  const shortcut = "Alt+Space";
  try {
    if (await gs.isRegistered(shortcut)) await gs.unregister(shortcut);
    await gs.register(shortcut, async (e) => {
      if (e.state !== "Pressed") return;
      const w = getCurrentWindow();
      await w.show();
      await w.unminimize();
      await w.setFocus();
      open();
    });
  } catch {
    return () => undefined; // another app owns the shortcut: Ctrl/Cmd+K still works inside the window
  }
  return () => void gs.unregister(shortcut).catch(() => undefined);
}

export const modKey = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl";
