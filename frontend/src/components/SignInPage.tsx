"use client";
import { useState } from "react";
import { apiPost } from "@/lib/api";
import type { RoleUser } from "@/lib/types";

export function SignInPage({
  onSignedIn,
}: {
  onSignedIn: (user: RoleUser, token: string) => void;
}) {
  const [identifier, setIdentifier] = useState("");
  const [passcode, setPasscode] = useState("");
  const [showPass, setShowPass] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [ssoNote, setSsoNote] = useState("");

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setSsoNote("");
    setLoading(true);
    try {
      const res = await apiPost<{ ok: boolean; token: string; user: RoleUser }>("/api/auth/login", {
        identifier,
        passcode,
      });
      onSignedIn(res.user, res.token);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Invalid work email or password.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="signin-wrap">
      <header className="signin-topbar">
        <strong style={{ fontSize: 15, letterSpacing: "-0.02em" }}>Cosmochute</strong>
      </header>

      <main className="signin-main">
        <div className="signin-claude-card">
          <div style={{ textAlign: "center", marginBottom: 14 }}>
            <h1 className="signin-title">
              Sign in to Cosmochute
            </h1>
            <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>
              Engineering Workspace
            </p>
          </div>

          <button
            type="button"
            className="btn signin-sso-btn"
            onClick={() =>
              setSsoNote("Enter your assigned work email and password below.")
            }
          >
            <svg width="15" height="15" viewBox="0 0 21 21" aria-hidden="true">
              <rect x="1" y="1" width="9" height="9" fill="#f25022" />
              <rect x="11" y="1" width="9" height="9" fill="#7fba00" />
              <rect x="1" y="11" width="9" height="9" fill="#00a4ef" />
              <rect x="11" y="11" width="9" height="9" fill="#ffb900" />
            </svg>
            Continue with Microsoft
          </button>

          {ssoNote && (
            <div className="muted" style={{ fontSize: 12, textAlign: "center", marginTop: 8 }}>
              {ssoNote}
            </div>
          )}

          <div className="signin-divider">
            <span>OR</span>
          </div>

          <form onSubmit={handleSubmit}>
            <div style={{ marginBottom: 12 }}>
              <label htmlFor="signin-email" className="signin-label">
                Work email
              </label>
              <input
                id="signin-email"
                type="email"
                className="input signin-input"
                placeholder="name@cosmochute.com"
                value={identifier}
                onChange={(e) => setIdentifier(e.target.value)}
                autoComplete="username"
                required
              />
            </div>

            <div style={{ marginBottom: 16 }}>
              <label htmlFor="signin-pass" className="signin-label">
                Password
              </label>
              <div className="pw-field">
                <input
                  id="signin-pass"
                  type={showPass ? "text" : "password"}
                  className="input signin-input"
                  placeholder="Enter your password"
                  value={passcode}
                  onChange={(e) => setPasscode(e.target.value)}
                  autoComplete="current-password"
                  required
                />
                <button
                  type="button"
                  className="pw-eye-btn"
                  onClick={() => setShowPass(!showPass)}
                  aria-label={showPass ? "Hide password" : "Show password"}
                  title={showPass ? "Hide password" : "Show password"}
                >
                  {showPass ? (
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94" />
                      <path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19" />
                      <line x1="1" y1="1" x2="23" y2="23" />
                    </svg>
                  ) : (
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                      <circle cx="12" cy="12" r="3" />
                    </svg>
                  )}
                </button>
              </div>
            </div>

            {error && (
              <div className="badge bad" style={{ width: "100%", padding: "8px 10px", marginBottom: 12, borderRadius: 8 }}>
                {error}
              </div>
            )}

            <button
              type="submit"
              className="btn btn-primary"
              style={{ width: "100%", height: 40, fontSize: 13.5 }}
              disabled={loading}
            >
              {loading ? "Signing in..." : "Continue with email"}
            </button>
          </form>

          <p className="muted" style={{ margin: "16px 0 0", fontSize: 11.5, textAlign: "center" }}>
            Role-scoped document permissions &amp; audit logging
          </p>
        </div>
      </main>
    </div>
  );
}
