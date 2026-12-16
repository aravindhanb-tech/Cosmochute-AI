"use client";
import { useState } from "react";
import type { LiveToolsStatus } from "@/lib/types";

const STATE: Record<string, { label: string; cls: string }> = {
  ready: { label: "Ready", cls: "ok" },
  partial: { label: "Partly available", cls: "warn" },
  blocked: { label: "Not available", cls: "bad" },
  not_signed_in: { label: "Sign in", cls: "warn" },
  source_enforced: { label: "Connected", cls: "ok" },
};

const DECISION: Record<string, { label: string; cls: string }> = {
  ALLOW: { label: "Done", cls: "ok" },
  PARTIAL: { label: "Partly done", cls: "warn" },
  PENDING: { label: "Waiting for approval", cls: "warn" },
  SKIP: { label: "Skipped", cls: "warn" },
  BLOCKED: { label: "Not possible", cls: "bad" },
  DENY: { label: "Not allowed", cls: "bad" },
  ERROR: { label: "Failed", cls: "bad" },
};
const KIND: Record<string, string> = { run: "", stage: "Requested", inspect: "Reviewed", commit: "Approved", reject: "Cancelled", gate: "Refused" };

export function stateBadge(state?: string) {
  const s = STATE[state || ""] || { label: state || "Unknown", cls: "" };
  return <span className={`badge ${s.cls}`}>{s.label}</span>;
}

/** Real tool availability, granted Graph scopes and the live execution log (from the hash-chained audit ledger). */
export function LiveToolsPanel({ data, error, onRefresh }: { data: LiveToolsStatus | null; error: string; onRefresh: () => void }) {
  const [showScopes, setShowScopes] = useState(false);
  if (error) return <div className="card" style={{ padding: 12, fontSize: 12 }}>Live tool status unavailable: {error}</div>;
  if (!data) return <div className="card muted" style={{ padding: 12, fontSize: 12 }}>Reading live tool status…</div>;
  const id = data.identity as Record<string, unknown>;
  return (
    <div className="card" style={{ padding: 14, display: "grid", gap: 12 }}>
      <div className="between">
        <div className="muted" style={{ fontSize: 11 }}>{id.error ? String(id.error) : ""}</div>
        <div className="row" style={{ gap: 6 }}>
          {Object.entries(data.connectors).map(([k, c]) => (
            <span key={k} title={c.detail} className="row" style={{ gap: 4, fontSize: 11 }}>
              {k} {stateBadge(c.state)}
            </span>
          ))}
          <button type="button" className="filter-pill" onClick={onRefresh}>Refresh</button>
        </div>
      </div>

      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", fontSize: 12, borderCollapse: "collapse" }}>
          <thead>
            <tr className="muted" style={{ textAlign: "left" }}>
              <th style={{ padding: "4px 6px" }}>Capability</th><th>Status</th><th>Needs</th>
            </tr>
          </thead>
          <tbody>
            {data.tools.map((t) => (
              <tr key={t.name} style={{ borderTop: "1px solid var(--line)" }} title={t.description}>
                <td style={{ padding: "5px 6px" }}>
                  {t.label || t.description}
                  {t.tier === "WRITE" && <span className="muted" style={{ fontSize: 11 }}> · asks for your approval</span>}
                </td>
                <td>{stateBadge(t.state)}</td>
                <td className="muted" style={{ fontSize: 11 }}>
                  {t.missing?.length ? t.missing.map((m) => m.permission).join(", ") : t.state === "blocked" ? t.detail : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div>
        <button type="button" className="filter-pill" onClick={() => setShowScopes((v) => !v)}>
          {showScopes ? "Hide" : "Show"} granted Microsoft Graph scopes ({data.scopes?.length ?? 0})
        </button>
        {showScopes && (
          <div className="row" style={{ gap: 4, flexWrap: "wrap", marginTop: 6 }}>
            {(data.scopes || []).map((s) => <span key={s} className="badge">{s}</span>)}
          </div>
        )}
      </div>

      <div>
        <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 6 }}>Recent activity</div>
        {data.activity.length === 0 ? (
          <div className="muted" style={{ fontSize: 12 }}>Nothing yet. Ask a question in chat.</div>
        ) : (
          <div style={{ display: "grid", gap: 4, maxHeight: 260, overflowY: "auto" }}>
            {data.activity.map((a) => (
              <div key={a.hash} className="row" style={{ gap: 8, fontSize: 11, alignItems: "baseline" }}>
                <span className="muted" style={{ minWidth: 118 }}>{a.at}</span>
                <span className={`badge ${DECISION[a.decision]?.cls || ""}`}>
                  {KIND[a.kind] || DECISION[a.decision]?.label || a.decision}
                </span>
                <span style={{ flex: 1, minWidth: 0 }}>{a.label || a.tool}</span>
                <span className="muted">{a.summary}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
