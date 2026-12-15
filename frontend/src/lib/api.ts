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

async function request<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: body ? "POST" : "GET",
    headers: authHeaders(Boolean(body)),
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data as T;
}

export const apiGet = <T>(path: string, userId?: string): Promise<T> => {
  const sep = path.includes("?") ? "&" : "?";
  const url = userId ? `${path}${sep}user=${encodeURIComponent(userId)}` : path;
  return request<T>(url);
};

export const apiPost = <T>(path: string, body: unknown): Promise<T> => request<T>(path, body);

export const fileHref = (relPath: string, userId: string): string =>
  `${API_BASE}/file/${relPath}?user=${encodeURIComponent(userId)}`;
