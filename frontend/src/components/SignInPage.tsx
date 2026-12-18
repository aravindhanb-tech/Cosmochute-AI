"use client";
import { useEffect, useState } from "react";
import { apiGet, apiPost, microsoftLoginHref } from "@/lib/api";
import type { RoleUser } from "@/lib/types";

export function SignInPage({
  onSignedIn,
}: {
  onSignedIn: (user: RoleUser, token: string) => void;
}) {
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
      setSsoNote("Microsoft sign-in isn't configured on the backend yet.");
      return;
    }
    setMsBusy(true);
    window.location.href = microsoftLoginHref();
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
              The engineering OS for Teams, SharePoint, WayPoint and GitLab · sign in with your Microsoft work account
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
            {msBusy ? "Connecting to Microsoft..." : "Sign in with Microsoft"}
          </button>

          {ssoNote && (
            <div className="muted" style={{ fontSize: 12, textAlign: "center", marginTop: 8 }}>
              {ssoNote}
            </div>
          )}

          {error && (
            <div className="badge bad" style={{ width: "100%", padding: "8px 10px", marginTop: 12, borderRadius: 8 }}>
              {error}
            </div>
          )}

          <p className="muted" style={{ margin: "16px 0 0", fontSize: 11.5, textAlign: "center" }}>
            Works with your own access · every change waits for your approval · every action is audited
          </p>
        </div>
      </main>
    </div>
  );
}
