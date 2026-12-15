"use client";
import { useCallback, useEffect, useState } from "react";
import { apiGet, microsoftLoginHref } from "@/lib/api";
import type { RoleUser } from "@/lib/types";

type MsFile = { id: string; name: string; web_url?: string; modified?: string; modified_by?: string; is_folder?: boolean };
type MsSite = { id: string; name: string; web_url?: string };
type MsTeam = { id: string; name: string; description?: string };
type MsChannel = { id: string; name: string; web_url?: string };
type MsEvent = { subject: string; start?: string; organizer?: string; join_url?: string; web_url?: string };

type Overview = {
  connected: boolean;
  configured?: boolean;
  me?: { email?: string; name?: string; profile?: { jobTitle?: string } };
  recent_files?: MsFile[];
  sites?: MsSite[];
  teams?: MsTeam[];
  events?: MsEvent[];
};

const box: React.CSSProperties = {
  border: "1px solid var(--border, #e5e5e5)",
  borderRadius: 10,
  padding: "10px 12px",
  minWidth: 0,
};

/** Live data from the signed-in user's own Microsoft 365 tenant (SharePoint, OneDrive, Teams, Calendar). */
export function MicrosoftLivePanel({ actor, focus }: { actor: RoleUser; focus: "m365" | "teams" }) {
  const [data, setData] = useState<Overview | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<MsFile[] | null>(null);
  const [channels, setChannels] = useState<Record<string, MsChannel[]>>({});

  const load = useCallback(() => {
    setError("");
    apiGet<Overview>("/api/m365/overview", actor.user_id)
      .then(setData)
      .catch((e) => setError(e instanceof Error ? e.message : "Could not reach Microsoft 365."));
  }, [actor.user_id]);

  useEffect(() => {
    load();
  }, [load]);

  async function runSearch(e: React.FormEvent) {
    e.preventDefault();
    if (!query.trim()) return;
    try {
      setHits(await apiGet<MsFile[]>(`/api/m365/search?q=${encodeURIComponent(query.trim())}`, actor.user_id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Search failed.");
    }
  }

  async function toggleTeam(teamId: string) {
    if (channels[teamId]) {
      const next = { ...channels };
      delete next[teamId];
      setChannels(next);
      return;
    }
    try {
      const res = await apiGet<MsChannel[]>(`/api/m365/channels?team_id=${encodeURIComponent(teamId)}`, actor.user_id);
      setChannels({ ...channels, [teamId]: res });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load channels.");
    }
  }

  if (!data && !error) {
    return <div className="muted" style={{ fontSize: 12, padding: "8px 16px" }}>Checking your Microsoft 365 connection...</div>;
  }

  if (data && !data.connected) {
    return (
      <div style={{ ...box, margin: "10px 16px" }} className="row">
        <div style={{ flex: 1, fontSize: 12.5 }}>
          <b>Live Microsoft 365 not connected.</b>{" "}
          <span className="muted">
            {data.configured
              ? "Sign in with Microsoft to read your real SharePoint, OneDrive and Teams data."
              : "Add your Entra ID app (tenant, client ID, secret) to .env to enable Microsoft sign-in."}
          </span>
        </div>
        {data.configured && (
          <a className="btn btn-primary" style={{ fontSize: 12 }} href={microsoftLoginHref()}>
            Connect Microsoft account
          </a>
        )}
      </div>
    );
  }

  const fmt = (d?: string) => (d ? d.slice(0, 16).replace("T", " ") : "");
  const files = hits ?? data?.recent_files ?? [];

  return (
    <div style={{ margin: "10px 16px", display: "grid", gap: 10 }}>
      <div className="row" style={{ gap: 8, fontSize: 12.5 }}>
        <span className="badge ok">Live · Microsoft Graph</span>
        <span className="muted" style={{ flex: 1 }}>
          Signed in as <b>{data?.me?.name}</b> ({data?.me?.email})
        </span>
        <button type="button" className="btn" style={{ fontSize: 12 }} onClick={load}>Refresh</button>
      </div>
      {error && <div className="badge bad" style={{ padding: "6px 10px" }}>{error}</div>}

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 10 }}>
        {focus === "m365" && (
          <>
            <div style={box}>
              <form onSubmit={runSearch} className="row" style={{ gap: 6, marginBottom: 8 }}>
                <input
                  className="input"
                  style={{ flex: 1, fontSize: 12.5 }}
                  placeholder="Search SharePoint & OneDrive files..."
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
                <button className="btn" type="submit" style={{ fontSize: 12 }}>Search</button>
                {hits && (
                  <button className="btn" type="button" style={{ fontSize: 12 }} onClick={() => setHits(null)}>Clear</button>
                )}
              </form>
              <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 6 }}>{hits ? `Results (${hits.length})` : "Recent files"}</div>
              {files.length === 0 && <div className="muted" style={{ fontSize: 12 }}>No files found.</div>}
              {files.slice(0, 12).map((f) => (
                <div key={f.id} style={{ fontSize: 12, padding: "3px 0" }}>
                  {f.is_folder ? "📁 " : "📄 "}
                  <a href={f.web_url} target="_blank" rel="noreferrer">{f.name}</a>
                  <span className="muted"> · {fmt(f.modified)}{f.modified_by ? ` · ${f.modified_by}` : ""}</span>
                </div>
              ))}
            </div>
            <div style={box}>
              <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 6 }}>SharePoint sites ({data?.sites?.length ?? 0})</div>
              {(data?.sites || []).slice(0, 12).map((s) => (
                <div key={s.id} style={{ fontSize: 12, padding: "3px 0" }}>
                  <a href={s.web_url} target="_blank" rel="noreferrer">{s.name}</a>
                </div>
              ))}
            </div>
          </>
        )}

        {focus === "teams" && (
          <div style={box}>
            <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 6 }}>Your Teams ({data?.teams?.length ?? 0})</div>
            {(data?.teams || []).map((t) => (
              <div key={t.id} style={{ fontSize: 12, padding: "3px 0" }}>
                <button type="button" className="btn" style={{ fontSize: 11.5, padding: "2px 8px" }} onClick={() => toggleTeam(t.id)}>
                  {channels[t.id] ? "▾" : "▸"} {t.name}
                </button>
                {channels[t.id]?.map((c) => (
                  <div key={c.id} style={{ paddingLeft: 22 }}>
                    # <a href={c.web_url} target="_blank" rel="noreferrer">{c.name}</a>
                  </div>
                ))}
              </div>
            ))}
          </div>
        )}

        <div style={box}>
          <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 6 }}>Upcoming meetings</div>
          {(data?.events || []).length === 0 && <div className="muted" style={{ fontSize: 12 }}>No upcoming events.</div>}
          {(data?.events || []).map((ev, i) => (
            <div key={i} style={{ fontSize: 12, padding: "3px 0" }}>
              <b>{fmt(ev.start)}</b> {ev.subject} <span className="muted">· {ev.organizer}</span>
              {ev.join_url && (
                <> · <a href={ev.join_url} target="_blank" rel="noreferrer">Join</a></>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
