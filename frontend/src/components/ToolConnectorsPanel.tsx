"use client";
import { useState } from "react";
import { apiPost, fileHref } from "@/lib/api";
import type { RegisterRow, RoleUser, TeamsCard, WaypointCR, WaypointMilestone } from "@/lib/types";

export function ToolConnectorsPanel({
  actor,
  milestones,
  crs,
  teamsCards,
  registerRows,
  onStateChanged,
}: {
  actor: RoleUser;
  milestones: WaypointMilestone[];
  crs: WaypointCR[];
  teamsCards: TeamsCard[];
  registerRows: RegisterRow[];
  onStateChanged: () => void;
}) {
  const [subTab, setSubTab] = useState<"waypoint" | "teams_sp" | "mcp">("waypoint");
  const [mcpTool, setMcpTool] = useState("recall_procedure_graph");
  const [mcpQuery, setMcpQuery] = useState("");
  const [mcpResult, setMcpResult] = useState<string>("");

  async function runMcp() {
    const args: Record<string, string> = { actor_id: actor.user_id };
    if (mcpTool === "recall_procedure_graph") args.query = mcpQuery;
    if (mcpTool === "inspect_diff") args.target_id = mcpQuery.trim();
    const resp = await apiPost<Record<string, unknown>>("/api/mcp", {
      jsonrpc: "2.0",
      id: 1,
      method: "tools/call",
      params: { name: mcpTool, arguments: args },
    });
    setMcpResult(JSON.stringify(resp, null, 2));
    onStateChanged();
  }

  return (
    <div>
      <div className="between" style={{ marginBottom: 10 }}>
        <div>
          <h2 style={{ margin: "0 0 2px" }}>Connected Tools &amp; Documents</h2>
          <p className="muted" style={{ margin: 0 }}>
            Direct workspace integrations across WayPoint, Microsoft Teams, SharePoint, and tool endpoints. GitHub lives in Connected Apps → GitHub.
          </p>
        </div>
        <div className="row">
          <button className={`btn ${subTab === "waypoint" ? "btn-primary" : ""}`} onClick={() => setSubTab("waypoint")}>
            WayPoint
          </button>
          <button className={`btn ${subTab === "teams_sp" ? "btn-primary" : ""}`} onClick={() => setSubTab("teams_sp")}>
            Teams &amp; SharePoint
          </button>
          <button className={`btn ${subTab === "mcp" ? "btn-primary" : ""}`} onClick={() => setSubTab("mcp")}>
            MCP Server (JSON-RPC)
          </button>
        </div>
      </div>

      {subTab === "waypoint" && (
        <div className="grid-2">
          <div className="card">
            <h3 style={{ marginTop: 0 }}>Milestones ({milestones.length})</h3>
            {milestones.map((m) => (
              <div key={m.milestone_id} className="card" style={{ marginBottom: 8 }}>
                <div className="between">
                  <b>{m.title}</b>
                  <span className={`badge ${m.status.includes("Risk") ? "warn" : "ok"}`}>{m.status}</span>
                </div>
                <div className="muted" style={{ fontSize: 12 }}>
                  {m.milestone_id} · Due {m.due_date}
                </div>
                <div style={{ marginTop: 4 }}>{m.summary}</div>
              </div>
            ))}
          </div>
          <div className="card">
            <h3 style={{ marginTop: 0 }}>Change Requests ({crs.length})</h3>
            {crs.map((c) => (
              <div key={c.cr_id} className="card" style={{ marginBottom: 8 }}>
                <div className="between">
                  <b>
                    {c.cr_id} ({c.req_id})
                  </b>
                  <span className={`badge ${c.status === "Committed" ? "ok" : "warn"}`}>{c.status}</span>
                </div>
                <div style={{ fontSize: 13 }}>{c.diff.delta_summary}</div>
              </div>
            ))}
          </div>
        </div>
      )}

      {subTab === "teams_sp" && (
        <>
          <div className="card">
            <h3 style={{ marginTop: 0 }}>Microsoft Teams Adaptive Cards (Scoped to {actor.team_space})</h3>
            {teamsCards.length === 0 ? (
              <div className="muted">No Teams Adaptive Cards in this scoped Team Space yet.</div>
            ) : (
              teamsCards.map((c) => (
                <div key={c.card_id} className="card card-accent" style={{ marginBottom: 8 }}>
                  <div className="between">
                    <b>{c.title}</b>
                    <span className="badge purple">{c.team_space}</span>
                  </div>
                  <div style={{ marginTop: 4 }}>{c.summary}</div>
                  <div className="muted" style={{ fontSize: 11.5, marginTop: 4 }}>
                    {c.created_at} · Scope: {c.access_group}
                  </div>
                </div>
              ))
            )}
          </div>
          <div className="card">
            <h3 style={{ marginTop: 0 }}>SharePoint Document Register (ACL-Filtered)</h3>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Document</th>
                  <th>Title</th>
                  <th>Rev</th>
                  <th>Status</th>
                  <th>Released</th>
                  <th>Access</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {registerRows.map((r) => (
                  <tr key={`${r.doc_id}-${r.revision}`}>
                    <td className="mono">{r.doc_id}</td>
                    <td>{r.title}</td>
                    <td>{r.revision}</td>
                    <td>
                      <span className={`badge ${r.status === "Released" ? "ok" : ""}`}>{r.status}</span>
                    </td>
                    <td>{r.release_date}</td>
                    <td>{r.access_group}</td>
                    <td>
                      <a href={fileHref(r.file, actor.user_id)} target="_blank" rel="noreferrer">
                        Open
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {subTab === "mcp" && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Native MCP Server (POST /api/mcp · JSON-RPC 2.0)</h3>
          <div className="row" style={{ marginBottom: 10 }}>
            <select className="select" style={{ maxWidth: 280 }} value={mcpTool} onChange={(e) => setMcpTool(e.target.value)}>
              <option value="recall_procedure_graph">recall_procedure_graph</option>
              <option value="read_dual_memory">read_dual_memory</option>
              <option value="list_pending_approvals">list_pending_approvals</option>
              <option value="inspect_diff">inspect_diff (CR id)</option>
            </select>
            {(mcpTool === "recall_procedure_graph" || mcpTool === "inspect_diff") && (
              <input className="input" style={{ flex: 1 }} value={mcpQuery} placeholder={mcpTool === "inspect_diff" ? "CR id" : "What to recall"} onChange={(e) => setMcpQuery(e.target.value)} />
            )}
            <button className="btn btn-primary" onClick={runMcp}>
              Invoke MCP Tool
            </button>
          </div>
          {mcpResult && (
            <pre className="mono" style={{ fontSize: 12, background: "var(--surface-soft)", padding: 12, borderRadius: 8, overflowX: "auto" }}>
              {mcpResult}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
