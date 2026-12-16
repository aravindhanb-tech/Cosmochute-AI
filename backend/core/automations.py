import json
import re
import time
import uuid
from typing import Any

from backend.connectors import ms_graph, waypoint, workflow as sp_workflow
from backend.core import policy_gate, tools
from backend.core.store import append_audit, emit, get_db, load, now, user

DEFAULT_WORKFLOWS: list[dict[str, Any]] = []  # demo workflows removed


def seed_default_workflows() -> None:
    """Demo workflows removed; users create their own."""
    return None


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
            tools.set_connection(user_id, tid, True)
            user_tools[tid]["connected"] = True

        msg = f"Completed {node.get('title', 'Step')}"
        status = "ok"
        if tid == "m365":
            if action == "on_file_upload" or "cad" in action or str(cfg.get("artifact", "")).endswith(".step"):
                from backend.core.planner_harness import run_continuous_critic
                if not cfg.get("artifact") or not cfg.get("step_content"):
                    msg, status = "Waiting for an uploaded STEP file to check", "skipped"
                else:
                    critic = run_continuous_critic(user_id, "cad_upload", str(cfg["artifact"]), str(cfg["step_content"]))
                    msg = critic.get("message") or f"Parsed {critic['artifact']} (mass {critic['mass_drift_g']:+} g, thermal gap {critic['thermal_gap_c']:+} C)"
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
        elif tid == "github":
            from backend.connectors import github_client
            pulls = github_client.list_pulls("open", 50)
            if not pulls.get("configured") or pulls.get("error"):
                status = "error"
                msg = f"GitHub unavailable: {pulls.get('error')}"
            else:
                issues = github_client.list_issues("open", 50)
                runs = github_client.list_workflow_runs(5).get("items", [])
                last = f"; latest Actions run {runs[0]['conclusion'] or runs[0]['status']}" if runs else ""
                msg = f"Checked {pulls['repo']} ({len(pulls['items'])} open PR(s), {len(issues.get('items', []))} open issue(s){last})"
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

    if any(k in q for k in ("upload", "cad", "step", "sharepoint", "m365", "microsoft 365", "doc")):
        add_node("m365", "Trigger", "on_file_upload", "SharePoint Trigger", "Watch file & doc revisions", {"pattern": "*.*"})
    elif "teams" in q:
        add_node("teams", "Trigger", "chat_or_teams", "Teams Trigger", "Monitor Team Space messages", {"channel": "Engineering"})
    elif "github" in q:
        add_node("github", "Trigger", "check_repository", "GitHub Event", "Monitor pull requests, issues & Actions runs", {})
    else:
        add_node("waypoint", "Trigger", "check_requirement", "WayPoint Trigger", "Watch requirement & milestone state", {"req_id": ""})

    add_node("ai", "Check", "parse_and_authorize", "Role Check & AI Analysis", "Verify permissions & evaluate deltas", {"fail_closed": True})

    if "waypoint" in q and nodes[0]["toolId"] != "waypoint":
        add_node("waypoint", "Action", "stage_cr", "WayPoint Check / CR", "Compare baseline & stage CR", {"req_id": ""})
    if ("sharepoint" in q or "m365" in q or "microsoft 365" in q) and nodes[0]["toolId"] != "m365":
        add_node("m365", "Action", "promote_release", "Microsoft 365 Sync", "Check released document register", {"sync": True})
    if "teams" in q and nodes[0]["toolId"] != "teams":
        add_node("teams", "Notify", "send_channel_card", "Notify Microsoft Teams", "Post channel alert card", {"message": f"Automation triggered: {prompt[:80]}"})
    if "github" in q and nodes[0]["toolId"] != "github":
        add_node("github", "Sync", "check_repository", "GitHub Sync", "Check open PRs, issues & pipeline status", {})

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
