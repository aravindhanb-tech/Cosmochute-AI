"use client";
import { useEffect, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";
import type { LiveToolsStatus } from "@/lib/types";

type MemoryStatus = {
  mode: "on" | "read_only" | "off";
  savings: { recalls: number; replayed: number; helped: number; avg_tool_calls_replay: number | null;
    avg_tool_calls_baseline: number | null };
  graph: { procedures: unknown[] };
};

const MEMORY_MODES: { mode: MemoryStatus["mode"]; label: string; hint: string }[] = [
  { mode: "on", label: "Learn and reuse", hint: "Remembers the steps of tasks that worked and reuses them next time" },
  { mode: "read_only", label: "Reuse only", hint: "Reuses what it already knows but learns nothing new (demos, evaluations)" },
  { mode: "off", label: "Off", hint: "Every request is worked out from scratch" },
];

/** Consent switch for remembered workflows, with what reuse has saved so far. */
export function MemoryConsent({ user }: { user: string }) {
  const [mem, setMem] = useState<MemoryStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    apiGet<MemoryStatus>("/api/aios/memory", user).then(setMem).catch((e) => setErr(String(e?.message || e)));
  }, [user]);
  async function choose(mode: MemoryStatus["mode"]) {
    if (!mem || mem.mode === mode) return;
    setBusy(true);
    try {
      const r = await apiPost<{ mode: MemoryStatus["mode"] }>("/api/aios/memory/consent", { user, mode });
      setMem({ ...mem, mode: r.mode });
    } catch (e) {
      setErr(String((e as Error)?.message || e));
    } finally {
      setBusy(false);
    }
  }
  if (err) return <div className="muted" style={{ fontSize: 11 }}>Remembered workflows unavailable: {err}</div>;
  if (!mem) return null;
  const s = mem.savings;
  const saved = s.avg_tool_calls_baseline != null && s.avg_tool_calls_replay != null
    ? Math.max(0, s.avg_tool_calls_baseline - s.avg_tool_calls_replay) : null;
  return (
    <div style={{ display: "grid", gap: 6 }}>
      <div style={{ fontWeight: 600, fontSize: 12 }}>Remembered workflows</div>
      <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
        {MEMORY_MODES.map((m) => (
          <button key={m.mode} type="button" disabled={busy} title={m.hint}
            className={`filter-pill ${mem.mode === m.mode ? "active" : ""}`} onClick={() => choose(m.mode)}>
            {m.label}
          </button>
        ))}
      </div>
      <div className="muted" style={{ fontSize: 11 }}>
        {mem.graph.procedures.length} known workflow{mem.graph.procedures.length === 1 ? "" : "s"} · reused {s.replayed} time{s.replayed === 1 ? "" : "s"}
        {saved != null && s.replayed > 0 ? ` · about ${saved.toFixed(1)} fewer steps each time` : ""}
      </div>
    </div>
  );
}

const STATE: Record<string, { label: string; cls: string }> = {
  ready: { label: "Ready", cls: "ok" },
  partial: { label: "Partly available", cls: "warn" },
  blocked: { label: "Not available", cls: "bad" },
  not_signed_in: { label: "Sign in", cls: "warn" },
  source_enforced: { label: "Connected", cls: "ok" },
  not_configured: { label: "Not connected", cls: "warn" },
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
export function LiveToolsPanel({ data, error, onRefresh, user }: {
  data: LiveToolsStatus | null; error: string; onRefresh: () => void; user?: string;
}) {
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
            <span key={k} title={c.detail || undefined} className="row" style={{ gap: 4, fontSize: 11 }}>
              {({ microsoft: "Microsoft 365", github: "GitHub", waypoint: "WayPoint", index: "Documents" } as Record<string, string>)[k] || k}{" "}
              {stateBadge(c.state)}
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
              <tr key={t.name} style={{ borderTop: "1px solid var(--line)" }}>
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

      {user && <MemoryConsent user={user} />}

      <div>
        <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 6 }}>Recent activity</div>
        {data.activity.length === 0 ? (
          <div className="muted" style={{ fontSize: 12 }}>Nothing yet. Ask a question in chat.</div>
        ) : (
          <div style={{ display: "grid", gap: 4, maxHeight: 260, overflowY: "auto" }}>
            {data.activity.map((a) => (
              <div key={`${a.at}-${a.hash || a.tool}`} className="row" style={{ gap: 8, fontSize: 11, alignItems: "baseline" }}>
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
