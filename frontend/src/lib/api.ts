export const API_BASE = process.env.NEXT_PUBLIC_API_URL || "";

export const microsoftLoginHref = (): string => `${API_BASE}/api/auth/microsoft/login`;

function authHeaders(hasBody: boolean): Record<string, string> {
  const headers: Record<string, string> = {};
  if (hasBody) headers["Content-Type"] = "application/json";
  if (typeof window !== "undefined") {
    const token = window.localStorage.getItem("cosmo-token");
    if (token) headers["Authorization"] = `Bearer ${token}`;
  }
  return headers;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
async function request<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: body ? "POST" : "GET",
    headers: authHeaders(Boolean(body)),
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });
  const raw = await res.text();
  let data: any;
  try {
    data = raw ? JSON.parse(raw) : {};
  } catch {
    // A proxy timeout or crash returns plain text: show a clear message instead of a JSON parse error.
    throw new Error(
      res.status === 504 || res.status === 500
        ? "That took too long to answer. Try again, or ask about something more specific."
        : `Request failed (${res.status})`
    );
  }
  if (res.status === 401 && data?.session_expired && typeof window !== "undefined") {
    // One sign-in for the whole app: the Microsoft session behind this login ended, so return to
    // the login page once instead of every tool asking to sign in on its own.
    endSession();
  }
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data as T;
}

let ending = false;
export function endSession(): void {
  if (ending || typeof window === "undefined") return;
  ending = true;
  window.localStorage.removeItem("cosmo-token");
  window.localStorage.removeItem("cosmo-user");
  window.location.replace("/?ms_error=" + encodeURIComponent("Your Microsoft session ended. Sign in again."));
}

export const apiGet = <T>(path: string, userId?: string): Promise<T> => {
  const sep = path.includes("?") ? "&" : "?";
  const url = userId ? `${path}${sep}user=${encodeURIComponent(userId)}` : path;
  return request<T>(url);
};

export const apiPost = <T>(path: string, body: unknown): Promise<T> => request<T>(path, body);

export const fileHref = (relPath: string, userId: string): string =>
  `${API_BASE}/file/${relPath}?user=${encodeURIComponent(userId)}`;
