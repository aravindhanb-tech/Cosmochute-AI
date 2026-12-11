"use client";
import { useState } from "react";
import { apiPost, fileHref } from "@/lib/api";
import type { GitIssue, MergeRequest, RegisterRow, RoleUser, TeamsCard, WaypointCR, WaypointMilestone } from "@/lib/types";

export function ToolConnectorsPanel({
  actor,
  milestones,
  crs,
  teamsCards,
  registerRows,
  mrs,
  issues,
  repo,
  onStateChanged,
}: {
  actor: RoleUser;
  milestones: WaypointMilestone[];
  crs: WaypointCR[];
  teamsCards: TeamsCard[];
  registerRows: RegisterRow[];
  mrs: MergeRequest[];
  issues: GitIssue[];
  repo: Record<string, string>;
  onStateChanged: () => void;
}) {
  const [subTab, setSubTab] = useState<"waypoint" | "teams_sp" | "gitlab" | "mcp">("waypoint");
  const files = Object.keys(repo);
  const [selectedFile, setSelectedFile] = useState(files[0] || "config/torque_table.yaml");
  const [content, setContent] = useState((repo[files[0] || "config/torque_table.yaml"] || "").replace("F-25: 6.0", "F-25: 6.5"));
  const [branch, setBranch] = useState("fix/f25-torque-rev-d");
  const [mrTitle, setMrTitle] = useState("Update F-25 torque to 6.5 Nm per ICD Rev D");
  const [mrDesc, setMrDesc] = useState("Requirement KR-MECH-005 · Document KR-ICD-MECH-001 Rev D");
  const [gitMsg, setGitMsg] = useState("");
  const [mcpTool, setMcpTool] = useState("recall_procedure_graph");
  const [mcpQuery, setMcpQuery] = useState("Housing_v4.step REQ-089 drift");
  const [mcpResult, setMcpResult] = useState<string>("");

  async function openMr() {
    setGitMsg("");
    try {
      await apiPost("/api/mrs", {
        user: actor.user_id,
        branch,
        title: mrTitle,
        description: mrDesc,
        changes: { [selectedFile]: content },
      });
      setGitMsg("Merge request opened.");
      onStateChanged();
    } catch (e) {
      setGitMsg(e instanceof Error ? e.message : "Failed");
    }
  }

  async function pushMain() {
    const res = await apiPost<{ message: string }>("/api/push_main", { user: actor.user_id });
    setGitMsg(res.message);
    onStateChanged();
  }

  async function mrAction(kind: "approve" | "merge", id: string) {
    setGitMsg("");
    try {
      await apiPost(`/api/mrs/${kind}`, { user: actor.user_id, id });
      onStateChanged();
    } catch (e) {
      setGitMsg(e instanceof Error ? e.message : "Action failed");
    }
  }

  async function runMcp() {
    const args: Record<string, string> = { actor_id: actor.user_id };
    if (mcpTool === "recall_procedure_graph") args.query = mcpQuery;
    if (mcpTool === "inspect_diff") args.target_id = "CR-302";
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
            Direct workspace integrations across WayPoint, Microsoft Teams, SharePoint, GitLab, and tool endpoints.
          </p>
        </div>
        <div className="row">
          <button className={`btn ${subTab === "waypoint" ? "btn-primary" : ""}`} onClick={() => setSubTab("waypoint")}>
            WayPoint
          </button>
          <button className={`btn ${subTab === "teams_sp" ? "btn-primary" : ""}`} onClick={() => setSubTab("teams_sp")}>
            Teams &amp; SharePoint
          </button>
          <button className={`btn ${subTab === "gitlab" ? "btn-primary" : ""}`} onClick={() => setSubTab("gitlab")}>
            GitLab Rules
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

      {subTab === "gitlab" && (
        <>
          {gitMsg && <div className="card card-accent">{gitMsg}</div>}
          <div className="grid-2">
            <div className="card">
              <h3 style={{ marginTop: 0 }}>New Merge Request (Protected main)</h3>
              <label className="muted">File</label>
              <select
                className="select"
                value={selectedFile}
                onChange={(e) => {
                  setSelectedFile(e.target.value);
                  setContent((repo[e.target.value] || "").replace("F-25: 6.0", "F-25: 6.5"));
                }}
              >
                {files.map((f) => (
                  <option key={f}>{f}</option>
                ))}
              </select>
              <label className="muted" style={{ display: "block", marginTop: 8 }}>
                New Content
              </label>
              <textarea className="textarea mono" rows={6} value={content} onChange={(e) => setContent(e.target.value)} />
              <label className="muted" style={{ display: "block", marginTop: 8 }}>
                Branch
              </label>
              <input className="input" value={branch} onChange={(e) => setBranch(e.target.value)} />
              <label className="muted" style={{ display: "block", marginTop: 8 }}>
                Title
              </label>
              <input className="input" value={mrTitle} onChange={(e) => setMrTitle(e.target.value)} />
              <label className="muted" style={{ display: "block", marginTop: 8 }}>
                Description (requires KR-* or REQ-*)
              </label>
              <input className="input" value={mrDesc} onChange={(e) => setMrDesc(e.target.value)} />
              <div className="row" style={{ marginTop: 10 }}>
                <button className="btn btn-primary" onClick={openMr}>
                  Open Merge Request
                </button>
                <button className="btn" onClick={pushMain}>
                  Try Pushing Straight to main
                </button>
              </div>
            </div>

            <div>
              <div className="card">
                <h3 style={{ marginTop: 0 }}>CODEOWNERS</h3>
                <div className="muted">
                  <span className="mono">config/*</span> -&gt; 3D / CAD Design Engineer
                  <br />
                  <span className="mono">flight/*, platform/*</span> -&gt; Systems / AI Engineer
                  <br />
                  <span className="mono">.gitlab-ci.yml</span> -&gt; CEO / Leadership
                </div>
              </div>
              <div className="card">
                <h3 style={{ marginTop: 0 }}>Automated Issues ({issues.length})</h3>
                {issues.length === 0 ? (
                  <div className="muted">No automated issues yet. Commit CR-302 or release Rev D to generate one.</div>
                ) : (
                  issues.map((i) => (
                    <div key={i.id} style={{ marginBottom: 8 }}>
                      <b>
                        {i.id} {i.title}
                      </b>
                      <div className="muted" style={{ fontSize: 12 }}>
                        {i.body}
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>

          <div className="card">
            <h3 style={{ marginTop: 0 }}>Merge Requests ({mrs.length})</h3>
            {mrs.map((m) => (
              <div key={m.id} className="card" style={{ marginBottom: 8 }}>
                <div className="between">
                  <b>
                    {m.id} {m.title}
                  </b>
                  <span className={`badge ${m.status === "Merged" ? "ok" : "warn"}`}>{m.status}</span>
                </div>
                <div className="row" style={{ margin: "6px 0" }}>
                  {m.checks.map((c) => (
                    <span key={c.name} className={`badge ${c.ok ? "ok" : "bad"}`}>
                      {c.ok ? "✔" : "✘"} {c.name}: {c.detail}
                    </span>
                  ))}
                </div>
                {m.status === "Open" && (
                  <div className="row">
                    {Object.keys(m.approvals).includes(actor.user_id) && !m.approvals[actor.user_id] && (
                      <button className="btn btn-ok" onClick={() => mrAction("approve", m.id)}>
                        Approve MR
                      </button>
                    )}
                    <button className="btn" onClick={() => mrAction("merge", m.id)}>
                      Merge into main
                    </button>
                  </div>
                )}
              </div>
            ))}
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
              <option value="inspect_diff">inspect_diff (CR-302)</option>
            </select>
            {mcpTool === "recall_procedure_graph" && (
              <input className="input" style={{ flex: 1 }} value={mcpQuery} onChange={(e) => setMcpQuery(e.target.value)} />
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
