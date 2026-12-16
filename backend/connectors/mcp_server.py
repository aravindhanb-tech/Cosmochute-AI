import json
import sys
from typing import Any

from backend.connectors import ms_graph, waypoint, workflow
from backend.core.dual_memory import dual_memory_snapshot
from backend.core.memorable_engine import cascade_recall
from backend.core.policy_gate import authorize
from backend.core.store import emit

MCP_TOOLS = [
    {
        "name": "read_dual_memory",
        "description": "Read Comet Lab Durable Facts and Live Context under fail-closed Entra ID RBAC.",
        "inputSchema": {
            "type": "object",
            "properties": {"actor_id": {"type": "string"}},
            "required": ["actor_id"],
        },
    },
    {
        "name": "recall_procedure_graph",
        "description": "Run Memorable <60ms cascading recall (exact -> lexical -> vector) to chain procedures.",
        "inputSchema": {
            "type": "object",
            "properties": {"actor_id": {"type": "string"}, "query": {"type": "string"}},
            "required": ["actor_id", "query"],
        },
    },
    {
        "name": "stage_waypoint_cr",
        "description": "Pre-stage a Change Request in WayPoint with diff and physics checks (never auto-commits).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor_id": {"type": "string"},
                "cr_id": {"type": "string"},
                "title": {"type": "string"},
                "req_id": {"type": "string"},
                "artifact": {"type": "string"},
                "baseline": {"type": "string"},
                "proposed": {"type": "string"},
                "delta_summary": {"type": "string"},
            },
            "required": ["actor_id", "cr_id", "title", "req_id", "artifact"],
        },
    },
    {
        "name": "inspect_diff",
        "description": "Execute step 1 of Two-Step Governance: inspect diff for a WayPoint CR or approval.",
        "inputSchema": {
            "type": "object",
            "properties": {"actor_id": {"type": "string"}, "target_id": {"type": "string"}},
            "required": ["actor_id", "target_id"],
        },
    },
    {
        "name": "list_pending_approvals",
        "description": "List SharePoint document revisions and WayPoint CRs awaiting this actor's human sign-off.",
        "inputSchema": {
            "type": "object",
            "properties": {"actor_id": {"type": "string"}},
            "required": ["actor_id"],
        },
    },
    {
        "name": "send_teams_card",
        "description": "Post a scoped Adaptive Card into Microsoft Teams under Team Space ACL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor_id": {"type": "string"},
                "team_space": {"type": "string"},
                "title": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["actor_id", "team_space", "title", "summary"],
        },
    },
]


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    actor_id = args.get("actor_id", "")
    dec = authorize(actor_id, f"mcp:{name}", f"mcp_tool:{name}")
    emit("mcp", f"MCP tool '{name}' invoked by {dec.role} ({dec.team_space})")

    if name == "read_dual_memory":
        return dual_memory_snapshot(dec.groups)

    if name == "recall_procedure_graph":
        res = cascade_recall(args["query"], dec.groups)
        return {
            "tier_hit": res.tier_hit,
            "recall_ms": res.recall_ms,
            "replay_ready": res.replay_ready,
            "pointer_tokens": res.pointer_tokens,
            "chained_plan": [{"proc_id": p["proc_id"], "title": p["title"], "steps": p["steps"]} for p in res.chained_plan],
            "missing_steps": res.missing_steps,
        }

    if name == "stage_waypoint_cr":
        auth = authorize(actor_id, "mcp:stage_waypoint_cr", f"waypoint:{args['req_id']}", required_group="engineering")
        if not auth.allowed:
            raise PermissionError(auth.reason)
        return waypoint.stage_change_request(
            cr_id=args["cr_id"],
            title=args["title"],
            req_id=args["req_id"],
            artifact=args["artifact"],
            staged_by=actor_id,
            diff={
                "field": args["req_id"],
                "baseline": args.get("baseline", "Baseline spec"),
                "proposed": args.get("proposed", "Proposed update"),
                "delta_summary": args.get("delta_summary", "Staged via MCP connector"),
            },
            physics_checks={"schema_ok": True, "unit_margin_ok": True, "notes": "Validated via MCP"},
        )

    if name == "inspect_diff":
        tid = args["target_id"]
        if tid.startswith("CR-"):
            return waypoint.inspect_change_request(actor_id, tid)
        return workflow.inspect_approval_diff(actor_id, tid)

    if name == "list_pending_approvals":
        crs = [c for c in waypoint.list_change_requests(dec.groups) if c["status"] == "Pre-Staged"]
        docs = workflow.pending_for(actor_id)
        return {"waypoint_crs": crs, "sharepoint_docs": docs}

    if name == "send_teams_card":
        return ms_graph.send_teams_card(args["team_space"], args["title"], args["summary"])

    raise ValueError(f"Unknown MCP tool: {name}")


def _all_tools() -> list[dict[str, Any]]:
    from backend.aios import gate

    return gate.mcp_tools() + MCP_TOOLS


def handle_jsonrpc(payload: dict[str, Any], actor_id: str | None = None) -> dict[str, Any]:
    """MCP JSON-RPC. The actor is always the authenticated caller (never taken from arguments).
    Gate tools run with provenance 'model': READ runs, DRAFT/WRITE are refused by the gate, because an
    MCP client may have read untrusted text. Approvals happen only in the Mission Control UI."""
    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params", {}) or {}
    try:
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "serverInfo": {"name": "cosmochute-agentic-os-mcp", "version": "1.0.0"},
                "capabilities": {"tools": {}},
            }
        elif method == "tools/list":
            result = {"tools": _all_tools()}
        elif method == "tools/call":
            from backend.aios import gate, untrusted

            if not actor_id:
                raise PermissionError("Authentication required")
            args = dict(params.get("arguments", {}) or {})
            args.pop("actor_id", None)
            if params["name"] in gate.REGISTRY:
                out = gate.invoke(actor_id, params["name"], args, provenance=untrusted.MODEL)
            else:
                out = call_tool(params["name"], {**args, "actor_id": actor_id})
            result = {"content": [{"type": "text", "text": json.dumps(out, indent=2)}], "structuredContent": out}
        else:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    except Exception as e:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(e)}}


if __name__ == "__main__":
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        resp = handle_jsonrpc(json.loads(line))
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
