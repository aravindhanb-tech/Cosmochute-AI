"use client";
import { useEffect, useRef, useState } from "react";
import { apiPost } from "@/lib/api";
import type { RoleUser, ToolConnection, WorkflowEdge, WorkflowNode, WorkflowRecord } from "@/lib/types";
import { CloseIcon, ToolAppIcon } from "./AppIcons";

const NODE_W = 224;
const NODE_H = 84;

const NODE_TEMPLATES: {
  toolId: string;
  kind: string;
  action: string;
  title: string;
  subtitle: string;
  config: Record<string, unknown>;
}[] = [
  { toolId: "m365", kind: "Trigger", action: "on_file_upload", title: "M365 File Upload", subtitle: "Watch SharePoint uploads", config: { pattern: "*.step", artifact: "Housing_v4.step" } },
  { toolId: "m365", kind: "Action", action: "promote_release", title: "M365 Check Register", subtitle: "Read or update SharePoint docs", config: { doc_id: "KR-ICD-MECH-001" } },
  { toolId: "waypoint", kind: "Check", action: "check_requirement", title: "WayPoint Check", subtitle: "Check REQ-089 margins", config: { req_id: "REQ-089" } },
  { toolId: "waypoint", kind: "Action", action: "stage_cr", title: "WayPoint Stage CR", subtitle: "Pre-stage Change Request", config: { cr_id: "CR-302" } },
  { toolId: "teams", kind: "Notify", action: "send_channel_card", title: "Teams Channel Alert", subtitle: "Post Adaptive Card to Team", config: { channel: "Engineering" } },
  { toolId: "gitlab", kind: "Sync", action: "check_sync_issue", title: "GitLab Config Sync", subtitle: "Check MRs & YAML sync", config: { branch: "main" } },
  { toolId: "ai", kind: "Check", action: "ai_synthesize", title: "AI Router & Filter", subtitle: "Evaluate rules & route steps", config: { provider: "Hybrid" } },
];

const ACTION_OPTIONS: Record<string, { value: string; label: string }[]> = {
  m365: [
    { value: "on_file_upload", label: "On File / CAD Upload" },
    { value: "on_doc_draft", label: "On Document Draft Submitted" },
    { value: "promote_release", label: "Check / Release Document" },
  ],
  waypoint: [
    { value: "check_requirement", label: "Check Parameter Margin" },
    { value: "stage_cr", label: "Pre-Stage Change Request" },
  ],
  teams: [
    { value: "chat_or_teams", label: "On Teams / Chat Trigger" },
    { value: "send_channel_card", label: "Post Channel Alert Card" },
    { value: "route_approval", label: "Route Approval Notification" },
  ],
  gitlab: [
    { value: "check_sync_issue", label: "Check Repo & Open Sync Issue" },
  ],
  ai: [
    { value: "parse_and_authorize", label: "Verify Permissions & Parse" },
    { value: "extract_diff", label: "Extract Revision Diff" },
    { value: "ai_synthesize", label: "AI Planner / Branch Router" },
  ],
};

export function PlanGraphViewer({
  actor,
  workflows,
  selectedWorkflowId,
  onSelectWorkflowId,
  tools,
  onToggleConnectTool,
  onOpenToolWorkspace,
  onStateChanged,
}: {
  actor: RoleUser;
  workflows: WorkflowRecord[];
  selectedWorkflowId: string | null;
  onSelectWorkflowId: (id: string) => void;
  tools: ToolConnection[];
  onToggleConnectTool: (toolId: string, nextConnected: boolean) => Promise<void>;
  onOpenToolWorkspace: (toolId: string) => void;
  onStateChanged: () => void;
}) {
  const activeWf =
    workflows.find((w) => w.workflow_id === selectedWorkflowId) || workflows[0] || null;

  const [wfName, setWfName] = useState(activeWf?.name || "New Automation");
  const [wfActive, setWfActive] = useState<boolean>(activeWf?.active ?? true);
  const [nodes, setNodes] = useState<WorkflowNode[]>(activeWf?.nodes || []);
  const [edges, setEdges] = useState<WorkflowEdge[]>(activeWf?.edges || []);
  const [dirty, setDirty] = useState(false);

  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [connectingFromId, setConnectingFromId] = useState<string | null>(null);
  const [addMenuOpen, setAddMenuOpen] = useState(false);
  const [zoom, setZoom] = useState(1);

  const [running, setRunning] = useState(false);
  const [saving, setSaving] = useState(false);
  const [activeNodeIdx, setActiveNodeIdx] = useState(-1);
  const [nodeRunStates, setNodeRunStates] = useState<Record<string, { status: string; message: string }>>({});
  const [bannerMsg, setBannerMsg] = useState("");

  const dragRef = useRef<{ id: string; startX: number; startY: number; origX: number; origY: number } | null>(null);
  const addRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!activeWf) return;
    setWfName(activeWf.name);
    setWfActive(activeWf.active);
    setNodes(activeWf.nodes || []);
    setEdges(activeWf.edges || []);
    setDirty(false);
    setSelectedNodeId(null);
    setSelectedEdgeId(null);
    setConnectingFromId(null);
    setActiveNodeIdx(-1);
    setNodeRunStates({});
    setBannerMsg("");
  }, [activeWf?.workflow_id]);

  useEffect(() => {
    function handleOutside(e: MouseEvent) {
      if (addRef.current && !addRef.current.contains(e.target as Node)) setAddMenuOpen(false);
    }
    function handleEsc(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setConnectingFromId(null);
        setAddMenuOpen(false);
      }
    }
    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleEsc);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleEsc);
    };
  }, []);

  const toolMap = Object.fromEntries(tools.map((t) => [t.tool_id, t]));
  const selectedNode = nodes.find((n) => n.id === selectedNodeId) || null;
  const selectedEdge = edges.find((e) => e.id === selectedEdgeId) || null;

  function onPointerMove(e: React.PointerEvent<HTMLDivElement>) {
    if (!dragRef.current) return;
    const { id, startX, startY, origX, origY } = dragRef.current;
    const dx = (e.clientX - startX) / zoom;
    const dy = (e.clientY - startY) / zoom;
    setNodes((prev) =>
      prev.map((n) =>
        n.id === id ? { ...n, x: Math.max(16, Math.round(origX + dx)), y: Math.max(16, Math.round(origY + dy)) } : n
      )
    );
    setDirty(true);
  }

  function onPointerUp() {
    dragRef.current = null;
  }

  async function saveWorkflow(customPayload?: Partial<WorkflowRecord>, createNew?: boolean) {
    setSaving(true);
    try {
      const saved = await apiPost<WorkflowRecord>("/api/workflows/save", {
        user: actor.user_id,
        workflow_id: createNew ? "" : activeWf?.workflow_id || "",
        name: customPayload?.name ?? wfName,
        description: customPayload?.description ?? (activeWf?.description || "Connected node automation"),
        trigger_mode: activeWf?.trigger_mode || "automation",
        active: customPayload?.active ?? wfActive,
        nodes: customPayload?.nodes ?? nodes,
        edges: customPayload?.edges ?? edges,
      });
      setDirty(false);
      setBannerMsg(`Saved "${saved.name}".`);
      onSelectWorkflowId(saved.workflow_id);
      onStateChanged();
      return saved;
    } finally {
      setSaving(false);
    }
  }

  async function createNewWorkflow() {
    const starterNodes: WorkflowNode[] = [
      {
        id: "n1",
        toolId: "m365",
        kind: "Trigger",
        action: "on_file_upload",
        title: "M365 Trigger",
        subtitle: "Watch file upload",
        config: { pattern: "*.step" },
        x: 60,
        y: 140,
        inputs: ["Event"],
        outputs: ["File payload"],
      },
      {
        id: "n2",
        toolId: "waypoint",
        kind: "Action",
        action: "check_requirement",
        title: "WayPoint Check",
        subtitle: "Verify margins",
        config: { req_id: "REQ-089" },
        x: 350,
        y: 140,
        inputs: ["File payload"],
        outputs: ["Check status"],
      },
    ];
    const starterEdges: WorkflowEdge[] = [{ id: "e1", from: "n1", to: "n2", label: "then" }];
    await saveWorkflow(
      {
        name: `Automation ${workflows.length + 1}`,
        description: "Custom node workflow",
        active: true,
        nodes: starterNodes,
        edges: starterEdges,
      },
      true
    );
  }

  async function deleteCurrentWorkflow() {
    if (!activeWf || activeWf.owner_id === "shared") return;
    await apiPost("/api/workflows/delete", { user: actor.user_id, workflow_id: activeWf.workflow_id });
    setBannerMsg(`Deleted "${activeWf.name}".`);
    if (workflows[0]) onSelectWorkflowId(workflows[0].workflow_id);
    onStateChanged();
  }

  function addNode(tpl: (typeof NODE_TEMPLATES)[number]) {
    const nid = `n${Date.now().toString().slice(-4)}`;
    const maxRight = nodes.reduce((mx, n) => Math.max(mx, n.x), 40);
    const newNode: WorkflowNode = {
      id: nid,
      toolId: tpl.toolId,
      kind: tpl.kind,
      action: tpl.action,
      title: tpl.title,
      subtitle: tpl.subtitle,
      config: { ...tpl.config },
      x: nodes.length === 0 ? 60 : Math.min(1140, maxRight + 260),
      y: 140 + ((nodes.length % 2) * 80 - 30),
      inputs: ["Input"],
      outputs: [tpl.subtitle],
    };
    setNodes((prev) => [...prev, newNode]);
    if (selectedNodeId && selectedNodeId !== nid) {
      setEdges((prev) => [...prev, { id: `e${Date.now()}`, from: selectedNodeId, to: nid, label: "then" }]);
    }
    setSelectedNodeId(nid);
    setAddMenuOpen(false);
    setDirty(true);
  }

  function updateNode(nid: string, patch: Partial<WorkflowNode>) {
    setNodes((prev) => prev.map((n) => (n.id === nid ? { ...n, ...patch } : n)));
    setDirty(true);
  }

  function deleteNode(nid: string) {
    setNodes((prev) => prev.filter((n) => n.id !== nid));
    setEdges((prev) => prev.filter((e) => e.from !== nid && e.to !== nid));
    if (selectedNodeId === nid) setSelectedNodeId(null);
    if (connectingFromId === nid) setConnectingFromId(null);
    setDirty(true);
  }

  function completeConnection(targetNodeId: string) {
    if (!connectingFromId || connectingFromId === targetNodeId) {
      setConnectingFromId(null);
      return;
    }
    const exists = edges.some((e) => e.from === connectingFromId && e.to === targetNodeId);
    if (!exists) {
      setEdges((prev) => [
        ...prev,
        { id: `e${Date.now().toString().slice(-5)}`, from: connectingFromId, to: targetNodeId, label: "next" },
      ]);
      setDirty(true);
    }
    setConnectingFromId(null);
  }

  async function runWorkflow() {
    if (running || !activeWf) return;
    setRunning(true);
    setBannerMsg("Running workflow...");
    setNodeRunStates({});
    let runWfId = activeWf.workflow_id;
    if (dirty) {
      const saved = await saveWorkflow();
      if (saved) runWfId = saved.workflow_id;
    }
    for (let i = 0; i < nodes.length; i++) {
      setActiveNodeIdx(i);
      await new Promise((r) => setTimeout(r, 180));
    }
    try {
      const res = await apiPost<{
        ok: boolean;
        summary: string;
        latency_ms: number;
        node_results: { node_id: string; status: string; message: string }[];
      }>("/api/workflows/run", {
        user: actor.user_id,
        workflow_id: runWfId,
      });
      const map: Record<string, { status: string; message: string }> = {};
      for (const nr of res.node_results || []) {
        map[nr.node_id] = { status: nr.status, message: nr.message };
      }
      setNodeRunStates(map);
      setBannerMsg(`Completed in ${res.latency_ms} ms: ${res.summary}`);
      onStateChanged();
    } catch (e) {
      setBannerMsg(e instanceof Error ? e.message : "Run failed");
    } finally {
      setRunning(false);
    }
  }

  const stageW = Math.max(1380, nodes.reduce((m, n) => Math.max(m, n.x + NODE_W + 120), 1380));
  const stageH = Math.max(430, nodes.reduce((m, n) => Math.max(m, n.y + NODE_H + 120), 430));

  return (
    <div className="wf-shell">
      {/* Row 1: Saved workflows switcher + New Workflow */}
      <div className="between" style={{ marginBottom: 8 }}>
        <div className="row" style={{ gap: 6 }}>
          {workflows.map((w) => (
            <button
              key={w.workflow_id}
              type="button"
              className={`btn ${activeWf?.workflow_id === w.workflow_id ? "btn-primary" : ""}`}
              style={{ fontSize: 12, padding: "5px 10px" }}
              onClick={() => onSelectWorkflowId(w.workflow_id)}
            >
              <span
                style={{
                  width: 6,
                  height: 6,
                  borderRadius: 999,
                  background: w.active ? "var(--ok)" : "var(--muted)",
                }}
              />
              <span>{w.name}</span>
            </button>
          ))}
          <button
            type="button"
            className="btn"
            style={{ fontSize: 12, padding: "5px 10px" }}
            onClick={createNewWorkflow}
          >
            + New workflow
          </button>
        </div>

        <div className="row" style={{ gap: 6 }}>
          <button type="button" className="btn" onClick={() => setZoom((z) => Math.max(0.65, +(z - 0.1).toFixed(1)))} aria-label="Zoom out">-</button>
          <span className="mono muted" style={{ fontSize: 12, minWidth: 36, textAlign: "center" }}>{Math.round(zoom * 100)}%</span>
          <button type="button" className="btn" onClick={() => setZoom((z) => Math.min(1.3, +(z + 0.1).toFixed(1)))} aria-label="Zoom in">+</button>
        </div>
      </div>

      {/* Row 2: Active Workflow Controls (+ Add Node, Name, Connect Hint, Save, Run) */}
      {activeWf && (
        <div className="between" style={{ marginBottom: 8 }}>
          <div className="row" style={{ gap: 6 }}>
            <input
              className="input"
              style={{ width: 210, height: 30, fontSize: 12.5, fontWeight: 600 }}
              value={wfName}
              onChange={(e) => {
                setWfName(e.target.value);
                setDirty(true);
              }}
              aria-label="Workflow name"
            />
            <button
              type="button"
              className={`badge ${wfActive ? "ok" : ""}`}
              style={{ cursor: "pointer", padding: "5px 10px", fontSize: 11.5 }}
              onClick={() => {
                const next = !wfActive;
                setWfActive(next);
                saveWorkflow({ active: next });
              }}
            >
              {wfActive ? "Active" : "Paused"}
            </button>

            <div style={{ position: "relative" }} ref={addRef}>
              <button
                type="button"
                className="btn"
                style={{ fontSize: 12, padding: "5px 10px" }}
                onClick={() => setAddMenuOpen(!addMenuOpen)}
              >
                + Add node
              </button>
              {addMenuOpen && (
                <div className="composer-popover" style={{ top: "calc(100% + 6px)", bottom: "auto", width: 256 }}>
                  <div className="chat-section-label" style={{ padding: "2px 8px" }}>Connected Tool Nodes</div>
                  {NODE_TEMPLATES.map((tpl, i) => (
                    <button key={i} type="button" className="menu-item" onClick={() => addNode(tpl)}>
                      <span className="row" style={{ gap: 8 }}>
                        <ToolAppIcon id={tpl.toolId} size={15} />
                        <span>{tpl.title}</span>
                      </span>
                      <span className="muted" style={{ fontSize: 10.5 }}>{tpl.kind}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="row" style={{ gap: 6 }}>
            {activeWf.owner_id !== "shared" && (
              <button type="button" className="btn btn-bad" style={{ fontSize: 12, padding: "5px 9px" }} onClick={deleteCurrentWorkflow}>
                Delete
              </button>
            )}
            <button
              type="button"
              className="btn"
              style={{ fontSize: 12, padding: "5px 10px" }}
              disabled={saving}
              onClick={() => saveWorkflow()}
            >
              {saving ? "Saving..." : dirty ? "Save *" : "Saved"}
            </button>
            <button
              type="button"
              className="btn btn-primary"
              style={{ fontSize: 12, padding: "5px 12px" }}
              disabled={running}
              onClick={runWorkflow}
            >
              {running ? "Running..." : "▶ Run workflow"}
            </button>
          </div>
        </div>
      )}

      {connectingFromId && (
        <div className="badge warn" style={{ marginBottom: 6, padding: "5px 10px" }}>
          Wiring from &ldquo;{nodes.find((n) => n.id === connectingFromId)?.title}&rdquo; — click any target node&rsquo;s left dot to connect (Esc to cancel).
        </div>
      )}

      {bannerMsg && !connectingFromId && (
        <div className="badge ok" style={{ marginBottom: 6, padding: "5px 10px" }}>
          {bannerMsg}
        </div>
      )}

      {/* Visual Node Canvas with both horizontal & vertical bar-only scrollbars */}
      <div
        className="wf-canvas"
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerLeave={onPointerUp}
        onClick={() => {
          setSelectedEdgeId(null);
          if (connectingFromId) setConnectingFromId(null);
        }}
      >
        <div
          className="wf-stage"
          style={{
            width: stageW,
            height: stageH,
            transform: `scale(${zoom})`,
            transformOrigin: "top left",
          }}
        >
          <svg className="wf-svg" width={stageW} height={stageH}>
            <defs>
              <marker id="wf-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1 L 8 5 L 0 9 z" fill="currentColor" />
              </marker>
            </defs>
            {edges.map((edge) => {
              const src = nodes.find((n) => n.id === edge.from);
              const dst = nodes.find((n) => n.id === edge.to);
              if (!src || !dst) return null;
              const x1 = src.x + NODE_W;
              const y1 = src.y + NODE_H / 2;
              const x2 = dst.x;
              const y2 = dst.y + NODE_H / 2;
              const dx = Math.max(46, Math.abs(x2 - x1) * 0.45);
              const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
              const midX = (x1 + x2) / 2;
              const midY = (y1 + y2) / 2;
              const srcIdx = nodes.findIndex((n) => n.id === edge.from);
              const lit = activeNodeIdx >= srcIdx && srcIdx >= 0;
              const isEdgeSelected = selectedEdgeId === edge.id;

              return (
                <g
                  key={edge.id}
                  style={{
                    color: isEdgeSelected ? "var(--accent)" : lit ? "var(--ok)" : "var(--line-strong)",
                    pointerEvents: "auto",
                    cursor: "pointer",
                  }}
                  onClick={(e) => {
                    e.stopPropagation();
                    setSelectedEdgeId(edge.id);
                    setSelectedNodeId(null);
                  }}
                >
                  <path
                    d={d}
                    fill="none"
                    stroke="currentColor"
                    strokeWidth={isEdgeSelected ? 2.6 : lit ? 2.4 : 1.7}
                    strokeDasharray={running && lit ? "6 4" : undefined}
                    markerEnd="url(#wf-arrow)"
                  />
                  <g transform={`translate(${midX}, ${midY - 8})`}>
                    <rect
                      x="-36"
                      y="-10"
                      width="72"
                      height="18"
                      rx="9"
                      fill="var(--surface)"
                      stroke={isEdgeSelected ? "var(--accent)" : "var(--line)"}
                    />
                    <text textAnchor="middle" y="2" fontSize="10" fill="var(--muted)" fontWeight="600">
                      {edge.label || "next"}
                    </text>
                  </g>
                </g>
              );
            })}
          </svg>

          {nodes.map((node, idx) => {
            const conn = toolMap[node.toolId];
            const runInfo = nodeRunStates[node.id];
            const isActive = activeNodeIdx === idx && running;
            const isDone = Boolean(runInfo) || activeNodeIdx > idx;
            const isSelected = selectedNodeId === node.id;
            const isWireSource = connectingFromId === node.id;

            return (
              <div
                key={node.id}
                className={`wf-node ${isSelected ? "selected" : ""} ${isActive ? "running" : isDone ? "done" : ""}`}
                style={{ left: node.x, top: node.y, width: NODE_W, minHeight: NODE_H }}
                onPointerDown={(e) => {
                  if ((e.target as HTMLElement).closest(".wf-port")) return;
                  dragRef.current = {
                    id: node.id,
                    startX: e.clientX,
                    startY: e.clientY,
                    origX: node.x,
                    origY: node.y,
                  };
                }}
                onClick={(e) => {
                  e.stopPropagation();
                  if (connectingFromId && connectingFromId !== node.id) {
                    completeConnection(node.id);
                    return;
                  }
                  setSelectedNodeId(node.id);
                  setSelectedEdgeId(null);
                }}
              >
                {/* Left Input Port */}
                <button
                  type="button"
                  className={`wf-port left ${connectingFromId && connectingFromId !== node.id ? "target-ready" : ""}`}
                  title="Connect incoming wire here"
                  aria-label={`Connect to ${node.title}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    if (connectingFromId) completeConnection(node.id);
                  }}
                />
                {/* Right Output Port */}
                <button
                  type="button"
                  className={`wf-port right ${isWireSource ? "wiring" : ""}`}
                  title="Click to wire output to another node"
                  aria-label={`Connect from ${node.title}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    setConnectingFromId(isWireSource ? null : node.id);
                  }}
                />

                <div className="between" style={{ marginBottom: 4 }}>
                  <span className="row" style={{ gap: 6 }}>
                    <ToolAppIcon id={node.toolId} size={16} />
                    <span className="muted" style={{ fontSize: 10.5, fontWeight: 700, textTransform: "uppercase" }}>
                      {node.kind}
                    </span>
                  </span>
                  {conn && (
                    <span
                      style={{
                        width: 7,
                        height: 7,
                        borderRadius: 999,
                        background: conn.connected ? "var(--ok)" : "var(--line-strong)",
                      }}
                      title={conn.connected ? `${conn.name} connected` : `${conn.name} not connected`}
                    />
                  )}
                </div>
                <div style={{ fontWeight: 600, fontSize: 12.5, lineHeight: 1.25 }}>{node.title}</div>
                <div className="muted" style={{ fontSize: 11, marginTop: 2, lineHeight: 1.3 }}>
                  {runInfo ? runInfo.message : node.subtitle}
                </div>
              </div>
            );
          })}
        </div>

        {/* Edge Editor Floating Card */}
        {selectedEdge && (
          <div className="wf-inspector" onClick={(e) => e.stopPropagation()}>
            <div className="between" style={{ marginBottom: 8 }}>
              <b>Connection Setup</b>
              <button type="button" className="icon-btn" onClick={() => setSelectedEdgeId(null)} aria-label="Close">
                <CloseIcon size={15} />
              </button>
            </div>
            <label className="muted" style={{ fontSize: 11.5 }}>Condition / Label</label>
            <input
              className="input"
              style={{ marginTop: 4, marginBottom: 10 }}
              value={selectedEdge.label || ""}
              onChange={(e) => {
                const val = e.target.value;
                setEdges((prev) => prev.map((ed) => (ed.id === selectedEdge.id ? { ...ed, label: val } : ed)));
                setDirty(true);
              }}
            />
            <button
              type="button"
              className="btn btn-bad"
              style={{ width: "100%", fontSize: 12 }}
              onClick={() => {
                setEdges((prev) => prev.filter((ed) => ed.id !== selectedEdge.id));
                setSelectedEdgeId(null);
                setDirty(true);
              }}
            >
              Remove Connection
            </button>
          </div>
        )}

        {/* Node Setup & Connected App Config Drawer */}
        {selectedNode && (
          <div className="wf-inspector" onClick={(e) => e.stopPropagation()}>
            <div className="between" style={{ marginBottom: 8 }}>
              <div className="row" style={{ gap: 8 }}>
                <ToolAppIcon id={selectedNode.toolId} size={18} />
                <b>Node Setup</b>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={() => setSelectedNodeId(null)}
                aria-label="Close node setup"
              >
                <CloseIcon size={15} />
              </button>
            </div>

            <div style={{ marginBottom: 7 }}>
              <label className="muted" style={{ fontSize: 11 }}>Title</label>
              <input
                className="input"
                style={{ height: 30, fontSize: 12 }}
                value={selectedNode.title}
                onChange={(e) => updateNode(selectedNode.id, { title: e.target.value })}
              />
            </div>

            <div className="grid-2" style={{ gap: 6, marginBottom: 7 }}>
              <div>
                <label className="muted" style={{ fontSize: 11 }}>Platform</label>
                <select
                  className="select"
                  style={{ height: 30, fontSize: 12, padding: "2px 6px" }}
                  value={selectedNode.toolId}
                  onChange={(e) => {
                    const tid = e.target.value;
                    const firstAction = ACTION_OPTIONS[tid]?.[0]?.value || "action";
                    updateNode(selectedNode.id, { toolId: tid, action: firstAction });
                  }}
                >
                  <option value="m365">Microsoft 365</option>
                  <option value="waypoint">WayPoint</option>
                  <option value="teams">Microsoft Teams</option>
                  <option value="gitlab">GitLab</option>
                  <option value="ai">AI Planner</option>
                </select>
              </div>
              <div>
                <label className="muted" style={{ fontSize: 11 }}>Step Type</label>
                <select
                  className="select"
                  style={{ height: 30, fontSize: 12, padding: "2px 6px" }}
                  value={selectedNode.kind}
                  onChange={(e) => updateNode(selectedNode.id, { kind: e.target.value })}
                >
                  <option value="Trigger">Trigger</option>
                  <option value="Check">Check</option>
                  <option value="Action">Action</option>
                  <option value="Notify">Notify</option>
                  <option value="Gate">Gate</option>
                  <option value="Sync">Sync</option>
                </select>
              </div>
            </div>

            <div style={{ marginBottom: 7 }}>
              <label className="muted" style={{ fontSize: 11 }}>Action / Event</label>
              <select
                className="select"
                style={{ height: 30, fontSize: 12, padding: "2px 6px" }}
                value={selectedNode.action}
                onChange={(e) => updateNode(selectedNode.id, { action: e.target.value })}
              >
                {(ACTION_OPTIONS[selectedNode.toolId] || ACTION_OPTIONS.ai).map((op) => (
                  <option key={op.value} value={op.value}>{op.label}</option>
                ))}
              </select>
            </div>

            <div style={{ marginBottom: 9 }}>
              <label className="muted" style={{ fontSize: 11 }}>Target / Description</label>
              <input
                className="input"
                style={{ height: 30, fontSize: 12 }}
                value={selectedNode.subtitle}
                onChange={(e) => updateNode(selectedNode.id, { subtitle: e.target.value })}
              />
            </div>

            {selectedNode.toolId !== "ai" && toolMap[selectedNode.toolId] && (
              <div className="between" style={{ marginBottom: 8, padding: "6px 8px", borderRadius: 7, background: "var(--surface-soft)" }}>
                <span className={`badge ${toolMap[selectedNode.toolId].connected ? "ok" : ""}`}>
                  {toolMap[selectedNode.toolId].connected ? "Connected" : "Not connected"}
                </span>
                {toolMap[selectedNode.toolId].connected ? (
                  <button
                    type="button"
                    className="btn"
                    style={{ fontSize: 11, padding: "3px 8px" }}
                    onClick={() => onOpenToolWorkspace(selectedNode.toolId)}
                  >
                    Open App
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ fontSize: 11, padding: "3px 8px" }}
                    onClick={() => onToggleConnectTool(selectedNode.toolId, true)}
                  >
                    Connect
                  </button>
                )}
              </div>
            )}

            <div className="row" style={{ gap: 6 }}>
              <button
                type="button"
                className="btn"
                style={{ flex: 1, fontSize: 11.5 }}
                onClick={() => setConnectingFromId(selectedNode.id)}
              >
                Connect to node →
              </button>
              <button
                type="button"
                className="btn btn-bad"
                style={{ fontSize: 11.5 }}
                onClick={() => deleteNode(selectedNode.id)}
              >
                Delete
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
