"use client";
import type { BedrockGatewayStatus, DualMemorySnapshot, RoleUser } from "@/lib/types";

export function DualMemoryPanel({
  actor,
  memory,
  bedrock,
}: {
  actor: RoleUser;
  memory: DualMemorySnapshot | null;
  bedrock: BedrockGatewayStatus | null;
}) {
  if (!memory) return <div className="card muted">Loading Dual-Horizon Memory...</div>;

  return (
    <div>
      <div className="between" style={{ marginBottom: 10 }}>
        <div>
          <h2 style={{ margin: "0 0 2px" }}>Engineering Memory &amp; Tracked Parameters</h2>
          <p className="muted" style={{ margin: 0 }}>
            Released specifications, tracked engineering limits, and live workspace state ({actor.groups.join(", ")}).
          </p>
        </div>
        <span className="badge">Store Connected</span>
      </div>

      {bedrock && (
        <div className="card card-ok">
          <div className="between">
            <b>Model Gateway</b>
            <span className="badge">{bedrock.active_provider}</span>
          </div>
          <div className="row" style={{ marginTop: 8 }}>
            <span className="badge">Model: {bedrock.bedrock_model_id}</span>
            <span className="badge">Region: {bedrock.aws_region}</span>
            <span className="badge ok">Zero Data Retention: {String(bedrock.zero_data_retention)}</span>
            <span className="badge ok">Access Guardrails: {String(bedrock.policy_gate_enforced)}</span>
          </div>
        </div>
      )}

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Tracked Engineering Parameters</h3>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>ID</th>
                <th>Parameter</th>
                <th>Baseline</th>
                <th>Current</th>
                <th>Limit</th>
                <th>Source</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {(memory.durable_facts.tracked_parameters || []).map((p) => (
                <tr key={p.param_id}>
                  <td className="mono">{p.param_id}</td>
                  <td>{p.name}</td>
                  <td className="mono">
                    {p.baseline_value} {p.unit}
                  </td>
                  <td className="mono">
                    {p.current_value} {p.unit}
                  </td>
                  <td className="mono">
                    {p.limit_value} {p.unit}
                  </td>
                  <td>{p.source_ref}</td>
                  <td>
                    <span className={`badge ${p.status === "Nominal" || p.status === "Committed" ? "ok" : "warn"}`}>
                      {p.status}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="grid-2">
        <div className="card card-ok">
          <h3 style={{ marginTop: 0 }}>Durable Facts (Slow-Changing Company Truth)</h3>
          <div className="row" style={{ marginBottom: 10 }}>
            <span className="badge ok">
              Released Reqs: {memory.durable_facts.released_requirements_count} / {memory.durable_facts.requirements_count}
            </span>
            <span className="badge brand">Docs visible: {memory.durable_facts.documents.length}</span>
            <span className="badge warn">
              Quarantined Injections: {memory.durable_facts.quarantined_injections.length}
            </span>
          </div>

          <b style={{ fontSize: 13 }}>Scoped SOPs &amp; Commercial Records</b>
          {memory.durable_facts.sops.map((s) => (
            <div key={s.fact_id} className="card" style={{ marginTop: 8, marginBottom: 8 }}>
              <div className="between">
                <b>
                  {s.fact_id} · {s.title}
                </b>
                <span className="badge">{s.access_group}</span>
              </div>
              <div style={{ fontSize: 12.5, marginTop: 4 }}>{s.text}</div>
            </div>
          ))}

          {memory.durable_facts.quarantined_injections.length > 0 && (
            <div className="card card-bad" style={{ marginTop: 10 }}>
              <b>Prompt-Injection Quarantine (Dropped Before Indexing)</b>
              {memory.durable_facts.quarantined_injections.map((q, i) => (
                <div key={i} className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  <span className="mono">
                    {q.doc_id} Rev {q.revision} ({q.section})
                  </span>
                  : {q.text.slice(0, 140)}...
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="card card-accent">
          <h3 style={{ marginTop: 0 }}>Live Context (Real-Time Tool &amp; EventBridge State)</h3>
          <div className="row" style={{ marginBottom: 10 }}>
            <span className="badge warn">WayPoint CRs: {memory.live_context.waypoint_change_requests.length}</span>
            <span className="badge">Pending SharePoint: {memory.live_context.pending_sharepoint_approvals.length}</span>
            <span className="badge">
              {memory.live_context.github?.configured
                ? `GitHub ${memory.live_context.github.repo}: ${memory.live_context.github.open_pulls.length} open PRs · ${memory.live_context.github.open_issues.length} issues`
                : "GitHub not connected"}
            </span>
          </div>

          <b style={{ fontSize: 13 }}>Recent Live Events</b>
          {memory.live_context.live_events.length === 0 ? (
            <div className="muted" style={{ marginTop: 6 }}>
              No recent CAD or requirement change events yet.
            </div>
          ) : (
            memory.live_context.live_events.map((ev, i) => (
              <div key={i} className="card" style={{ marginTop: 8, marginBottom: 8 }}>
                <div className="between">
                  <b className="mono">{String(ev.event_id)}</b>
                  <span className="badge warn">{String(ev.status)}</span>
                </div>
                <div className="muted" style={{ fontSize: 12 }}>
                  {String(ev.source)} · {String(ev.artifact)} · {String(ev.created_at)}
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
