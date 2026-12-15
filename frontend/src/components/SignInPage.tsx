"use client";
import { useEffect, useState } from "react";
import { apiGet, apiPost, microsoftLoginHref } from "@/lib/api";
import type { RoleUser } from "@/lib/types";
import { EyeIcon, EyeOffIcon } from "./AppIcons";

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
  const [msConfigured, setMsConfigured] = useState<boolean | null>(null);
  const [msBusy, setMsBusy] = useState(false);

  useEffect(() => {
    const saved = localStorage.getItem("cosmo-theme");
    document.documentElement.setAttribute("data-theme", saved === "dark" ? "dark" : "light");

    apiGet<{ configured: boolean }>("/api/auth/microsoft/status")
      .then((res) => setMsConfigured(Boolean(res.configured)))
      .catch(() => setMsConfigured(false));

    // Returning from Microsoft Entra ID sign-in (?ms_code=... or ?ms_error=...)
    const params = new URLSearchParams(window.location.search);
    const msCode = params.get("ms_code");
    const msError = params.get("ms_error");
    if (msCode || msError) {
      window.history.replaceState(null, "", window.location.pathname);
    }
    if (msError) {
      setError(msError);
    } else if (msCode) {
      setMsBusy(true);
      apiPost<{ ok: boolean; token: string; user: RoleUser }>("/api/auth/microsoft/exchange", { ms_code: msCode })
        .then((res) => onSignedIn(res.user, res.token))
        .catch((err) => setError(err instanceof Error ? err.message : "Microsoft sign-in failed."))
        .finally(() => setMsBusy(false));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function handleMicrosoftSignIn() {
    setError("");
    if (msConfigured === false) {
      setSsoNote("Microsoft sign-in isn't configured yet (MICROSOFT_TENANT_ID / CLIENT_ID / CLIENT_SECRET in .env).");
      return;
    }
    setMsBusy(true);
    window.location.href = microsoftLoginHref();
  }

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
        <strong style={{ fontSize: 15, letterSpacing: "-0.02em" }}>Cosmo Assistant</strong>
      </header>

      <main className="signin-main">
        <div className="signin-claude-card">
          <div style={{ textAlign: "center", marginBottom: 14 }}>
            <h1 className="signin-title">
              Sign in to Cosmo Assistant
            </h1>
            <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>
              CosmoChute Internal Engineering Chat · Sign in with your Microsoft work account
            </p>
          </div>

          <button
            type="button"
            className="btn signin-sso-btn"
            onClick={handleMicrosoftSignIn}
            disabled={msBusy}
          >
            <svg width="15" height="15" viewBox="0 0 21 21" aria-hidden="true">
              <rect x="1" y="1" width="9" height="9" fill="#f25022" />
              <rect x="11" y="1" width="9" height="9" fill="#7fba00" />
              <rect x="1" y="11" width="9" height="9" fill="#00a4ef" />
              <rect x="11" y="11" width="9" height="9" fill="#ffb900" />
            </svg>
            {msBusy ? "Connecting to Microsoft..." : "Continue with Microsoft"}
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
                  {showPass ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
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
