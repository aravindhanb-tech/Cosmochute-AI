"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { apiGet } from "@/lib/api";

export type ActivityItem = { kind: string; title: string; when?: string | null; url?: string | null; where?: string | null };
type ActivityResponse = { app: string; items: ActivityItem[]; skipped?: string[]; connected?: boolean };

const ROUTES: Record<string, string> = {
  m365: "/api/m365/activity?app=m365",
  teams: "/api/m365/activity?app=teams",
  gitlab: "/api/gitlab/activity",
};

function when(d?: string | null): string {
  if (!d) return "";
  const t = new Date(d.endsWith("Z") || /[+-]\d\d:\d\d$/.test(d) ? d : `${d}Z`);
  if (Number.isNaN(t.getTime())) return d.slice(0, 16).replace("T", " ");
  return t.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** The person's own recent activity inside one connected app: each item links straight to it in that app. */
export function AppActivity({ app, userId, kinds }: { app: string; userId: string; kinds?: string[] }) {
  const [data, setData] = useState<ActivityResponse | null>(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("all");

  const load = useCallback(() => {
    const route = ROUTES[app];
    if (!route) return;
    setError("");
    apiGet<ActivityResponse>(route, userId)
      .then(setData)
      .catch((e) => setError(String(e?.message || e)));
  }, [app, userId]);

  useEffect(() => { load(); }, [load]);

  const available = useMemo(() => kinds ?? Array.from(new Set((data?.items || []).map((i) => i.kind))), [data, kinds]);
  const items = (data?.items || []).filter((i) => filter === "all" || i.kind === filter);

  return (
    <div className="app-activity">
      <div className="between" style={{ gap: 8, marginBottom: 8 }}>
        <div className="row" style={{ gap: 4, flexWrap: "wrap" }}>
          {["all", ...available].map((k) => (
            <button key={k} type="button" className={`filter-pill ${filter === k ? "active" : ""}`} onClick={() => setFilter(k)}>
              {k === "all" ? "All" : k}
            </button>
          ))}
        </div>
        <button type="button" className="icon-btn" title="Refresh" aria-label="Refresh" onClick={load}>
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
            <path d="M21 12a9 9 0 1 1-2.64-6.36" /><path d="M21 3v6h-6" />
          </svg>
        </button>
      </div>
      {error && <div className="muted" style={{ fontSize: 12 }}>Couldn&apos;t load activity just now.</div>}
      {(data?.skipped || []).map((s) => (
        <div key={s} className="muted" style={{ fontSize: 12, marginBottom: 4 }}>{s}</div>
      ))}
      {!data && !error && <div className="muted" style={{ fontSize: 12 }}>Loading...</div>}
      {data && items.length === 0 && !(data.skipped || []).length && (
        <div className="muted" style={{ fontSize: 12.5, padding: "8px 0" }}>Nothing here yet.</div>
      )}
      <div className="app-activity-list">
        {items.map((i, n) => (
          <div key={`${i.kind}:${i.url || i.title}:${n}`} className="app-activity-row">
            <span className="badge" style={{ flexShrink: 0 }}>{i.kind}</span>
            <div style={{ minWidth: 0, flex: 1 }}>
              {i.url ? (
                <a className="app-activity-title" href={i.url} target="_blank" rel="noreferrer" title={i.title}>{i.title}</a>
              ) : (
                <span className="app-activity-title" title={i.title}>{i.title}</span>
              )}
              {i.where && <div className="muted app-activity-meta">{i.where}</div>}
            </div>
            <span className="muted" style={{ fontSize: 11.5, whiteSpace: "nowrap", flexShrink: 0 }}>{when(i.when)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
