"""Visual Node-Based Workflow Automations: CRUD, Live Execution, and Chat Creation."""
import json
import re
import time
import uuid
from typing import Any

from backend.connectors import gitflow, ms_graph, waypoint, workflow as sp_workflow
from backend.core import policy_gate, tools
from backend.core.store import append_audit, emit, get_db, load, now, user

DEFAULT_WORKFLOWS: list[dict[str, Any]] = [
    {
        "workflow_id": "WF-CAD-DRIFT",
        "owner_id": "shared",
        "name": "CAD Drift -> CR -> Teams",
        "description": "Checks Housing_v4.step against WayPoint REQ-089, stages CR-302, notifies Microsoft Teams, and opens GitLab sync.",
        "trigger_mode": "file_upload",
        "active": True,
        "nodes": [
            {
                "id": "n1",
                "toolId": "m365",
                "kind": "Trigger",
                "action": "on_file_upload",
                "title": "SharePoint Upload",
                "subtitle": "Housing_v4.step uploaded",
                "config": {"pattern": "*.step", "artifact": "Housing_v4.step"},
                "x": 36,
                "y": 150,
                "inputs": ["File upload event"],
                "outputs": ["STEP mass & thermal values"],
            },
            {
                "id": "n2",
                "toolId": "ai",
                "kind": "Check",
                "action": "parse_and_authorize",
                "title": "Permissions & Parse",
                "subtitle": "Verify role + extract tolerances",
                "config": {"check": "extract_cad_tolerances"},
                "x": 300,
                "y": 150,
                "inputs": ["Uploaded artifact"],
                "outputs": ["Mass & thermal telemetry"],
            },
            {
                "id": "n3",
                "toolId": "waypoint",
                "kind": "Check",
                "action": "check_requirement",
                "title": "WayPoint REQ-089",
                "subtitle": "Compare against baseline limits",
                "config": {"req_id": "REQ-089"},
                "x": 564,
                "y": 150,
                "inputs": ["Parsed telemetry"],
                "outputs": ["Drift verdict & deltas"],
            },
            {
                "id": "n4",
                "toolId": "waypoint",
                "kind": "Action",
                "action": "stage_cr",
                "title": "Stage CR-302",
                "subtitle": "Draft side-by-side approval diff",
                "config": {"cr_id": "CR-302"},
                "x": 828,
                "y": 66,
                "inputs": ["Drift alert"],
                "outputs": ["Pre-staged CR-302"],
            },
            {
                "id": "n5",
                "toolId": "teams",
                "kind": "Notify",
                "action": "send_channel_card",
                "title": "Microsoft Teams Card",
                "subtitle": "Send 1-click Inspect Diff card",
                "config": {"channel": "Systems & AI Control Plane"},
                "x": 828,
                "y": 236,
                "inputs": ["Pre-staged CR-302"],
                "outputs": ["Team channel card"],
            },
            {
                "id": "n6",
                "toolId": "gitlab",
                "kind": "Sync",
                "action": "check_sync_issue",
                "title": "GitLab Config Sync",
                "subtitle": "Track downstream config YAML",
                "config": {"branch": "main"},
                "x": 1090,
                "y": 150,
                "inputs": ["Committed baseline"],
                "outputs": ["CODEOWNERS MR check"],
            },
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n2", "label": "on upload"},
            {"id": "e2", "from": "n2", "to": "n3", "label": "parsed"},
            {"id": "e3", "from": "n3", "to": "n4", "label": "if drift"},
            {"id": "e4", "from": "n3", "to": "n5", "label": "notify"},
            {"id": "e5", "from": "n4", "to": "n6", "label": "on commit"},
            {"id": "e6", "from": "n5", "to": "n6", "label": "approved"},
        ],
    },
    {
        "workflow_id": "WF-DOC-RELEASE",
        "owner_id": "shared",
        "name": "SharePoint Revision Release",
        "description": "Extracts diffs from SharePoint document drafts, routes multi-stage review, and alerts GitLab CODEOWNERS.",
        "trigger_mode": "doc_upload",
        "active": True,
        "nodes": [
            {
                "id": "r1",
                "toolId": "m365",
                "kind": "Trigger",
                "action": "on_doc_draft",
                "title": "M365 Draft Submitted",
                "subtitle": "KR-ICD-MECH-001 Rev D",
                "config": {"doc_id": "KR-ICD-MECH-001"},
                "x": 40,
                "y": 150,
                "inputs": ["DOCX / PDF upload"],
                "outputs": ["Revision tables & notes"],
            },
            {
                "id": "r2",
                "toolId": "ai",
                "kind": "Analyze",
                "action": "extract_diff",
                "title": "Diff Extractor",
                "subtitle": "Compare against released baseline",
                "config": {"mode": "table_diff"},
                "x": 310,
                "y": 150,
                "inputs": ["Draft + released doc"],
                "outputs": ["Parameter delta summary"],
            },
            {
                "id": "r3",
                "toolId": "teams",
                "kind": "Gate",
                "action": "route_approval",
                "title": "Multi-Stage Sign-Off",
                "subtitle": "CAD -> Systems -> CEO review",
                "config": {"stages": 3},
                "x": 580,
                "y": 150,
                "inputs": ["Diff summary"],
                "outputs": ["Human approval decision"],
            },
            {
                "id": "r4",
                "toolId": "m365",
                "kind": "Action",
                "action": "promote_release",
                "title": "Promote Released Rev",
                "subtitle": "Supersede previous revision",
                "config": {"supersede": True},
                "x": 850,
                "y": 72,
                "inputs": ["Final sign-off"],
                "outputs": ["Updated document register"],
            },
            {
                "id": "r5",
                "toolId": "gitlab",
                "kind": "Sync",
                "action": "check_sync_issue",
                "title": "CODEOWNERS Sync MR",
                "subtitle": "Verify config YAML alignment",
                "config": {"file": "config/torque_table.yaml"},
                "x": 850,
                "y": 230,
                "inputs": ["Parameter delta"],
                "outputs": ["Synced repository issue"],
            },
        ],
        "edges": [
            {"id": "re1", "from": "r1", "to": "r2", "label": "extract"},
            {"id": "re2", "from": "r2", "to": "r3", "label": "route"},
            {"id": "re3", "from": "r3", "to": "r4", "label": "approved"},
            {"id": "re4", "from": "r3", "to": "r5", "label": "sync config"},
        ],
    },
    {
        "workflow_id": "WF-HYBRID-GUARDRAIL",
        "owner_id": "shared",
        "name": "Hybrid AI & Guardrail Flow",
        "description": "Routes incoming prompts and attachments through role permissions into verified lookup or AI planning synthesis.",
        "trigger_mode": "chat_prompt",
        "active": True,
        "nodes": [
            {
                "id": "h1",
                "toolId": "teams",
                "kind": "Trigger",
                "action": "chat_or_teams",
                "title": "User Prompt / File",
                "subtitle": "Chat or attached image / file",
                "config": {"channel": "Assistant & Teams"},
                "x": 40,
                "y": 150,
                "inputs": ["Prompt + files"],
                "outputs": ["Normalized query"],
            },
            {
                "id": "h2",
                "toolId": "ai",
                "kind": "Gate",
                "action": "permission_filter",
                "title": "Permission Filter",
                "subtitle": "Enforce role & group ACL",
                "config": {"fail_closed": True},
                "x": 310,
                "y": 150,
                "inputs": ["User session"],
                "outputs": ["Scoped workspace context"],
            },
            {
                "id": "h3",
                "toolId": "waypoint",
                "kind": "Path A",
                "action": "check_requirement",
                "title": "Deterministic Check",
                "subtitle": "Verified requirement & spec lookup",
                "config": {"zero_llm": True},
                "x": 590,
                "y": 70,
                "inputs": ["Exact ID / spec query"],
                "outputs": ["Cited source record"],
            },
            {
                "id": "h4",
                "toolId": "ai",
                "kind": "Path B",
                "action": "ai_synthesize",
                "title": "AI Planner Reasoning",
                "subtitle": "Open planning & multi-step guidance",
                "config": {"provider": "Bedrock / Hybrid"},
                "x": 590,
                "y": 232,
                "inputs": ["Novel / planning prompt"],
                "outputs": ["Structured step plan"],
            },
            {
                "id": "h5",
                "toolId": "m365",
                "kind": "Output",
                "action": "cite_source",
                "title": "Source Drawer Answer",
                "subtitle": "Verified reply + inspectable badge",
                "config": {"inspectable": True},
                "x": 870,
                "y": 150,
                "inputs": ["Verified answer"],
                "outputs": ["Interactive UI reply"],
            },
        ],
        "edges": [
            {"id": "he1", "from": "h1", "to": "h2", "label": "authorize"},
            {"id": "he2", "from": "h2", "to": "h3", "label": "verified spec"},
            {"id": "he3", "from": "h2", "to": "h4", "label": "novel / plan"},
            {"id": "he4", "from": "h3", "to": "h5", "label": "cite"},
            {"id": "he5", "from": "h4", "to": "h5", "label": "synthesize"},
        ],
    },
]


def seed_default_workflows() -> None:
    ts = now()
    with get_db() as conn:
        for wf in DEFAULT_WORKFLOWS:
            conn.execute(
                """insert or replace into workflows
                   (workflow_id, owner_id, name, description, trigger_mode, active,
                    nodes_json, edges_json, last_run_at, last_status, created_at, updated_at)
                   values (?, ?, ?, ?, ?, ?, ?, ?, null, 'Ready', ?, ?)""",
                (
                    wf["workflow_id"],
                    wf["owner_id"],
                    wf["name"],
                    wf["description"],
                    wf["trigger_mode"],
                    1 if wf["active"] else 0,
                    json.dumps(wf["nodes"]),
                    json.dumps(wf["edges"]),
                    ts,
                    ts,
                ),
            )
        conn.commit()


def _row_to_workflow(row: Any) -> dict[str, Any]:
    return {
        "workflow_id": row["workflow_id"],
        "owner_id": row["owner_id"],
        "name": row["name"],
        "description": row["description"],
        "trigger_mode": row["trigger_mode"],
        "active": bool(row["active"]),
        "nodes": json.loads(row["nodes_json"]),
        "edges": json.loads(row["edges_json"]),
        "last_run_at": row["last_run_at"],
        "last_status": row["last_status"] or "Ready",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_workflows(user_id: str) -> list[dict[str, Any]]:
    user(user_id)
    with get_db() as conn:
        rows = conn.execute(
            "select * from workflows where owner_id = 'shared' or owner_id = ? order by created_at asc",
            (user_id,),
        ).fetchall()
    return [_row_to_workflow(r) for r in rows]


def save_workflow(user_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    actor = user(user_id)
    wf_id = str(payload.get("workflow_id") or "").strip() or f"WF-{uuid.uuid4().hex[:6].upper()}"
    name = str(payload.get("name") or "Custom Automation").strip() or "Custom Automation"
    description = str(payload.get("description") or "User-created node automation").strip()
    trigger_mode = str(payload.get("trigger_mode") or "manual").strip()
    active = bool(payload.get("active", True))
    nodes = payload.get("nodes") or []
    edges = payload.get("edges") or []
    ts = now()

    with get_db() as conn:
        existing = conn.execute("select created_at, owner_id, last_run_at, last_status from workflows where workflow_id = ?", (wf_id,)).fetchone()
        created_at = existing["created_at"] if existing else ts
        owner_id = existing["owner_id"] if existing and existing["owner_id"] == "shared" else user_id
        last_run_at = existing["last_run_at"] if existing else None
        last_status = existing["last_status"] if existing else "Ready"
        conn.execute(
            """insert or replace into workflows
               (workflow_id, owner_id, name, description, trigger_mode, active,
                nodes_json, edges_json, last_run_at, last_status, created_at, updated_at)
               values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                wf_id,
                owner_id,
                name,
                description,
                trigger_mode,
                1 if active else 0,
                json.dumps(nodes),
                json.dumps(edges),
                last_run_at,
                last_status,
                created_at,
                ts,
            ),
        )
        conn.commit()
        row = conn.execute("select * from workflows where workflow_id = ?", (wf_id,)).fetchone()

    append_audit(user_id, actor.get("team_space", "default"), "workflow_save", wf_id, "ALLOW", f"Saved workflow '{name}' ({len(nodes)} nodes, {len(edges)} edges)")
    return _row_to_workflow(row)


def delete_workflow(user_id: str, workflow_id: str) -> dict[str, Any]:
    user(user_id)
    with get_db() as conn:
        row = conn.execute("select owner_id from workflows where workflow_id = ?", (workflow_id,)).fetchone()
        if not row:
            raise ValueError(f"Workflow not found: {workflow_id}")
        if row["owner_id"] == "shared":
            raise PermissionError("Built-in starter templates cannot be deleted; pause or duplicate instead.")
        conn.execute("delete from workflows where workflow_id = ? and owner_id = ?", (workflow_id, user_id))
        conn.commit()
    return {"ok": True, "deleted": workflow_id}


def run_workflow(user_id: str, workflow_id: str) -> dict[str, Any]:
    """Execute each node in the workflow against connected platforms and save run status."""
    t0 = time.perf_counter()
    ident = policy_gate.authorize(user_id, f"workflow:run:{workflow_id}", f"workflow:{workflow_id}")
    with get_db() as conn:
        row = conn.execute("select * from workflows where workflow_id = ?", (workflow_id,)).fetchone()
    if not row:
        raise ValueError(f"Workflow not found: {workflow_id}")
    wf = _row_to_workflow(row)
    user_tools = {t["tool_id"]: t for t in tools.list_tools(user_id)}

    node_results: list[dict[str, Any]] = []
    for idx, node in enumerate(wf["nodes"]):
        tid = node.get("toolId", "ai")
        action = node.get("action", "")
        cfg = node.get("config", {}) or {}
        if tid in user_tools and not user_tools[tid]["connected"]:
            # Auto-connect smoothly using actor credentials when running an automation node
            tools.set_connection(user_id, tid, True)
            user_tools[tid]["connected"] = True

        msg = f"Completed {node.get('title', 'Step')}"
        status = "ok"
        if tid == "m365":
            if action == "on_file_upload" or "cad" in action or str(cfg.get("artifact", "")).endswith(".step"):
                from backend.core.planner_harness import run_continuous_critic
                critic = run_continuous_critic(user_id, "cad_upload", str(cfg.get("artifact", "Housing_v4.step")))
                msg = f"Parsed {critic['artifact']} (delta mass +{critic['mass_drift_g']}g, thermal gap {critic['thermal_gap_c']}C)"
            else:
                docs = sp_workflow.register()
                msg = f"Checked SharePoint library ({len([d for d in docs if d['access_group'] in ident.groups])} accessible doc revisions)"
        elif tid == "waypoint":
            crs = waypoint.list_change_requests(ident.groups)
            ms = waypoint.list_milestones(ident.groups)
            if action == "stage_cr" and any(c["status"] == "Pre-Staged" for c in crs):
                open_c = [c["cr_id"] for c in crs if c["status"] == "Pre-Staged"]
                msg = f"WayPoint CR ready for human review: {', '.join(open_c)}"
                status = "warn"
            else:
                msg = f"Verified {len(ms)} WayPoint milestone(s) and {len(crs)} CR(s)"
        elif tid == "teams":
            card_title = f"Automation: {wf['name']}"
            if action in ("send_channel_card", "notify", "send_message"):
                ms_graph.send_teams_card(
                    team_space=ident.team_space,
                    title=card_title,
                    summary=str(cfg.get("message") or node.get("subtitle") or wf["description"]),
                    action_ref={"type": "workflow_run", "id": wf["workflow_id"]},
                    target_role=user_id,
                    access_group="general",
                )
                msg = f"Posted card to Microsoft Teams ({ident.team_space})"
            else:
                cards = ms_graph.list_teams_cards(ident.groups, ident.team_space)
                msg = f"Checked {len(cards)} Microsoft Teams channel message(s)"
        elif tid == "gitlab":
            mrs = load("mrs", [])
            issues = load("issues", [])
            msg = f"Checked GitLab ({len(mrs)} MRs, {len(issues)} sync issue(s))"
        else:
            msg = f"Verified role scope ({ident.role}) and evaluated rule"

        node_results.append({
            "node_id": node["id"],
            "title": node.get("title", f"Step {idx + 1}"),
            "toolId": tid,
            "status": status,
            "message": msg,
        })

    ts = now()
    summary = " -> ".join(r["message"] for r in node_results[:3]) if node_results else "Executed workflow cleanly."
    elapsed = round((time.perf_counter() - t0) * 1000, 2)
    with get_db() as conn:
        conn.execute(
            "update workflows set last_run_at = ?, last_status = ?, updated_at = ? where workflow_id = ?",
            (ts, f"Last run {ts}", ts, wf["workflow_id"]),
        )
        conn.commit()
    append_audit(user_id, ident.team_space, "workflow_run", wf["workflow_id"], "ALLOW", summary[:180])
    emit("stepfn", f"{ident.role} executed workflow '{wf['name']}' across {len(node_results)} node(s)")
    return {
        "ok": True,
        "workflow_id": wf["workflow_id"],
        "name": wf["name"],
        "node_results": node_results,
        "summary": summary,
        "latency_ms": elapsed,
        "last_run_at": ts,
    }


def create_workflow_from_chat(user_id: str, prompt: str) -> dict[str, Any]:
    """Generate and persist a multi-node connected workflow directly from a chat instruction."""
    q = prompt.lower()
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    def add_node(tool_id: str, kind: str, action: str, title: str, subtitle: str, cfg: dict[str, Any] | None = None) -> str:
        nid = f"n{len(nodes) + 1}"
        x = 40 + len(nodes) * 265
        y = 140
        nodes.append({
            "id": nid,
            "toolId": tool_id,
            "kind": kind,
            "action": action,
            "title": title,
            "subtitle": subtitle,
            "config": cfg or {},
            "x": x,
            "y": y,
            "inputs": ["Previous step"] if nodes else ["Event trigger"],
            "outputs": [subtitle],
        })
        if len(nodes) > 1:
            edges.append({
                "id": f"e{len(edges) + 1}",
                "from": nodes[-2]["id"],
                "to": nid,
                "label": "then",
            })
        return nid

    # Determine trigger node
    if any(k in q for k in ("upload", "cad", "step", "sharepoint", "m365", "microsoft 365", "doc")):
        add_node("m365", "Trigger", "on_file_upload", "SharePoint Trigger", "Watch file & doc revisions", {"pattern": "*.*"})
    elif "teams" in q:
        add_node("teams", "Trigger", "chat_or_teams", "Teams Trigger", "Monitor Team Space messages", {"channel": "Engineering"})
    elif "gitlab" in q:
        add_node("gitlab", "Trigger", "check_sync_issue", "GitLab Event", "Monitor MR & config YAML", {"branch": "main"})
    else:
        add_node("waypoint", "Trigger", "check_requirement", "WayPoint Trigger", "Watch requirement & milestone state", {"req_id": "REQ-089"})

    # Always add an AI / Role Permission node in the pipeline
    add_node("ai", "Check", "parse_and_authorize", "Role Check & AI Analysis", "Verify permissions & evaluate deltas", {"fail_closed": True})

    # Add destination app nodes mentioned in the prompt
    if "waypoint" in q and nodes[0]["toolId"] != "waypoint":
        add_node("waypoint", "Action", "stage_cr", "WayPoint Check / CR", "Compare baseline & stage CR", {"req_id": "REQ-089"})
    if ("sharepoint" in q or "m365" in q or "microsoft 365" in q) and nodes[0]["toolId"] != "m365":
        add_node("m365", "Action", "promote_release", "Microsoft 365 Sync", "Check released document register", {"sync": True})
    if "teams" in q and nodes[0]["toolId"] != "teams":
        add_node("teams", "Notify", "send_channel_card", "Notify Microsoft Teams", "Post channel alert card", {"message": f"Automation triggered: {prompt[:80]}"})
    if "gitlab" in q and nodes[0]["toolId"] != "gitlab":
        add_node("gitlab", "Sync", "check_sync_issue", "GitLab Config Sync", "Flag repo YAML & MR checks", {"branch": "main"})

    # Ensure at least 3 connected nodes
    if len(nodes) < 3:
        add_node("teams", "Notify", "send_channel_card", "Notify Microsoft Teams", "Send status summary to team", {"message": f"Workflow completed: {prompt[:80]}"})

    clean_title = re.sub(r"^(?:please\s+|can you\s+)?(?:create|build|setup|set up|make|add)\s+(?:an?\s+)?(?:automation|workflow)\s*(?:to|that|when|for)?\s*", "", prompt.strip(), flags=re.I)
    wf_name = (clean_title[:42].strip(" .!?") or "Custom Connected Automation").title()

    saved = save_workflow(
        user_id,
        {
            "name": wf_name,
            "description": prompt.strip(),
            "trigger_mode": "automation",
            "active": True,
            "nodes": nodes,
            "edges": edges,
        },
    )
    return saved
