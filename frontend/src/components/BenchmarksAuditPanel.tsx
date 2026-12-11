"use client";
import { useState } from "react";
import { apiPost } from "@/lib/api";
import type { AuditEntry, BenchmarkRun, EventLog } from "@/lib/types";

export function BenchmarksAuditPanel({
  benchmarks,
  audit,
  events,
  onStateChanged,
}: {
  benchmarks: BenchmarkRun[];
  audit: { chain_verified: boolean; total: number; entries: AuditEntry[] } | null;
  events: EventLog[];
  onStateChanged: () => void;
}) {
  const [running, setRunning] = useState(false);
  const latest = benchmarks[0];

  async function runBenchmarks() {
    setRunning(true);
    try {
      await apiPost("/api/benchmarks/run", {});
      onStateChanged();
    } finally {
      setRunning(false);
    }
  }

  return (
    <div>
      <div className="between" style={{ marginBottom: 10 }}>
        <div>
          <h2 style={{ margin: "0 0 2px" }}>Verification &amp; Audit Ledger</h2>
          <p className="muted" style={{ margin: 0 }}>
            Automated checks across efficiency, deterministic replay, drift accuracy, and role access controls.
          </p>
        </div>
        <button className="btn btn-primary" disabled={running} onClick={runBenchmarks}>
          {running ? "Running Verification..." : "Run Verification Suite"}
        </button>
      </div>

      {latest ? (
        <div className="grid-4" style={{ marginBottom: 14 }}>
          <div className="card card-ok">
            <div className="muted">Tool Calls &amp; Token Savings</div>
            <div className="metric-val" style={{ color: "var(--ok)" }}>
              -{latest.token_savings_pct}% tokens
            </div>
            <div className="muted" style={{ fontSize: 12 }}>
              -{latest.tool_savings_pct}% tool calls ({latest.cold_tokens} -&gt; {latest.warm_tokens} tok)
            </div>
          </div>
          <div className="card card-ok">
            <div className="muted">Zero-LLM Replay Rate</div>
            <div className="metric-val" style={{ color: "var(--ok)" }}>
              {latest.zero_llm_replay_pct}%
            </div>
            <div className="muted" style={{ fontSize: 12 }}>Routine schema checks at 0 LLM tokens</div>
          </div>
          <div className="card card-ok">
            <div className="muted">Continuous Plan Accuracy</div>
            <div className="metric-val" style={{ color: "var(--brand)" }}>
              {latest.plan_accuracy_pct}%
            </div>
            <div className="muted" style={{ fontSize: 12 }}>Housing_v4.step (+45g / -2.5C vs REQ-089)</div>
          </div>
          <div className="card card-ok">
            <div className="muted">Fail-Closed RBAC Audit</div>
            <div className="metric-val" style={{ color: latest.rbac_exposure_count === 0 ? "var(--ok)" : "var(--bad)" }}>
              {latest.rbac_exposure_count} leaks
            </div>
            <div className="muted" style={{ fontSize: 12 }}>
              {latest.audit_coverage_pct}% SHA-256 ledger coverage
            </div>
          </div>
        </div>
      ) : (
        <div className="card muted">Click &quot;Run 4 Cloud Benchmarks&quot; to measure and store a benchmark snapshot.</div>
      )}

      <div className="grid-2">
        <div className="card">
          <div className="between" style={{ marginBottom: 8 }}>
            <h3 style={{ margin: 0 }}>Immutable SHA-256 Audit Ledger</h3>
            {audit && (
              <span className={`badge ${audit.chain_verified ? "ok" : "bad"}`}>
                {audit.chain_verified ? `Hash Chain Valid (${audit.total})` : "Chain Mismatch"}
              </span>
            )}
          </div>
          <div style={{ maxHeight: 340, overflowY: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Actor</th>
                  <th>Decision</th>
                  <th>Action / Detail</th>
                </tr>
              </thead>
              <tbody>
                {(audit?.entries || []).slice(0, 25).map((e) => (
                  <tr key={e.seq}>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {e.created_at}
                    </td>
                    <td className="mono" style={{ fontSize: 11.5 }}>
                      {e.actor_id}
                    </td>
                    <td>
                      <span className={`badge ${e.decision === "ALLOW" ? "ok" : "bad"}`}>{e.decision}</span>
                    </td>
                    <td style={{ fontSize: 12 }}>
                      <b>{e.action}</b>: {e.detail}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Activity Feed</h3>
          <div style={{ maxHeight: 340, overflowY: "auto" }}>
            {events.map((ev, i) => (
              <div key={i} style={{ padding: "7px 0", borderBottom: "1px solid var(--line)", fontSize: 12.5 }}>
                <span className="badge" style={{ marginRight: 6 }}>
                  {ev.channel.toUpperCase()}
                </span>
                <span className="muted mono" style={{ fontSize: 11, marginRight: 6 }}>
                  {ev.time}
                </span>
                <span>{ev.text}</span>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
