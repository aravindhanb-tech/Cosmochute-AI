"use client";
// Sign in to WayPoint with your own WayPoint account. The password goes straight to WayPoint's login (through the
// Cosmo backend, which keeps only WayPoint's session, never the password) and is cleared from this form at once.
import { useEffect, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";

type WpSession = {
  connected: boolean;
  automatic?: boolean;
  auto_available?: boolean;
  auto_error?: string;
  email?: string;
  name?: string;
  role?: string;
  ok?: boolean;
  error?: string;
};

export function WaypointSignIn({ userId }: { userId: string }) {
  const [s, setS] = useState<WpSession | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    apiGet<WpSession>("/api/waypoint/session", userId).then(setS).catch(() => setS({ connected: false }));
  }, [userId]);

  async function signIn(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr("");
    const pw = password;
    setPassword("");
    try {
      const r = await apiPost<WpSession>("/api/waypoint/signin", { user: userId, email, password: pw });
      if (r.ok && r.connected) setS(r);
      else setErr(r.error || "WayPoint sign-in failed.");
    } catch (x: unknown) {
      setErr(x instanceof Error ? x.message : String(x));
    } finally {
      setBusy(false);
    }
  }

  async function signOut() {
    setBusy(true);
    try {
      setS(await apiPost<WpSession>("/api/waypoint/signout", { user: userId }));
    } finally {
      setBusy(false);
    }
  }

  if (!s) return null;
  if (s.connected) {
    return (
      <div className="card row" style={{ justifyContent: "space-between", padding: "10px 14px", marginBottom: 12 }}>
        <span style={{ fontSize: 13 }}>
          {s.automatic ? "Connected to WayPoint through your Microsoft sign-in as " : "Signed in to WayPoint as "}
          <b>{s.name || s.email}</b>
          {s.email && s.name ? ` (${s.email})` : ""} · Cosmo shows exactly what WayPoint gives this account.
        </span>
        <button type="button" className="btn" disabled={busy} onClick={signOut} style={{ fontSize: 12 }}>
          Sign out of WayPoint
        </button>
      </div>
    );
  }
  return (
    <form className="card" onSubmit={signIn} style={{ padding: "12px 14px", marginBottom: 12, display: "grid", gap: 8, maxWidth: 520 }}>
      <b style={{ fontSize: 13 }}>Sign in to WayPoint</b>
      {s.auto_available && s.auto_error && (
        <span style={{ fontSize: 12 }}>Couldn&apos;t connect automatically: {s.auto_error}.</span>
      )}
      <span className="muted" style={{ fontSize: 12 }}>
        Use your own WayPoint account. Cosmo keeps only WayPoint&apos;s session, never your password.
      </span>
      <input
        type="email"
        autoComplete="username"
        placeholder="WayPoint email"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        required
        className="input"
      />
      <input
        type="password"
        autoComplete="current-password"
        placeholder="WayPoint password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        required
        className="input"
      />
      {err && <span style={{ color: "var(--bad, #b42318)", fontSize: 12 }}>{err}</span>}
      <div>
        <button type="submit" className="btn btn-primary" disabled={busy || !email || !password}>
          {busy ? "Signing in…" : "Sign in to WayPoint"}
        </button>
      </div>
    </form>
  );
}
