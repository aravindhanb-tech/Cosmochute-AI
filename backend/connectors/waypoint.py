"""WayPoint Engineering Connector: milestones, REQ-089 live specs, Change Requests (CR-302), and two-step commits."""
from typing import Any

from backend.connectors import gitflow, ms_graph
from backend.core.dual_memory import load_waypoint_state, record_live_event, save_waypoint_state
from backend.core.memorable_engine import record_verified_trace
from backend.core.policy_gate import enforce_human_approver
from backend.core.store import append_audit, emit, now, update_tracked_parameter, user


def list_milestones(groups: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
    wp = load_waypoint_state()
    out = []
    for m in wp.get("milestones", []):
        if "ORCHID" in m["title"] and "restricted" not in groups:
            continue
        out.append(m)
    return out


def list_change_requests(groups: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
    wp = load_waypoint_state()
    return [c for c in wp.get("change_requests", []) if c.get("access_group", "general") in groups]


def stage_change_request(
    cr_id: str,
    title: str,
    req_id: str,
    artifact: str,
    staged_by: str,
    diff: dict[str, Any],
    physics_checks: dict[str, Any],
    access_group: str = "general",
) -> dict[str, Any]:
    """Pre-stage a Change Request directly inside WayPoint (never auto-commits without human approval)."""
    wp = load_waypoint_state()
    existing = next((c for c in wp["change_requests"] if c["cr_id"] == cr_id), None)
    record = {
        "cr_id": cr_id,
        "title": title,
        "req_id": req_id,
        "artifact": artifact,
        "status": "Pre-Staged",
        "staged_by": staged_by,
        "inspected_by": None,
        "inspected_at": None,
        "approved_by": None,
        "created_at": now(),
        "committed_at": None,
        "diff": diff,
        "physics_checks": physics_checks,
        "access_group": access_group,
    }
    if existing:
        if existing["status"] == "Committed":
            return existing
        wp["change_requests"] = [record if c["cr_id"] == cr_id else c for c in wp["change_requests"]]
    else:
        wp["change_requests"].insert(0, record)

    # Flag milestone at risk when spec drift is pre-staged
    for m in wp.get("milestones", []):
        if req_id in m.get("linked_reqs", []):
            m["status"] = "At Risk — CR Pending"
    save_waypoint_state(wp)

    record_live_event(
        f"WP-{cr_id}",
        "waypoint",
        "cr_pre_staged",
        artifact,
        {"cr_id": cr_id, "req_id": req_id, "diff": diff},
        "Pre-Staged",
    )
    emit("waypoint", f"Pre-staged {cr_id} against {req_id} from {artifact} (awaiting two-step Inspect Diff -> Approve)")
    ms_graph.send_teams_card(
        team_space="space_systems_ai",
        title=f"WayPoint {cr_id} Pre-Staged ({req_id})",
        summary=f"{title} — {diff.get('delta_summary', '')}",
        action_ref={"type": "waypoint_cr", "id": cr_id},
        target_role="role_systems_ai",
        access_group=access_group,
    )
    return record


def inspect_change_request(actor_id: str, cr_id: str) -> dict[str, Any]:
    """Step 1 of Two-Step Human Governance: inspect side-by-side diff before Approve unlocks."""
    actor = user(actor_id)
    wp = load_waypoint_state()
    cr = next((c for c in wp["change_requests"] if c["cr_id"] == cr_id), None)
    if not cr:
        raise ValueError(f"Unknown Change Request: {cr_id}")
    if cr.get("access_group", "general") not in actor["groups"]:
        raise PermissionError(f"Fail-closed: {actor['role']} cannot inspect {cr_id}")
    cr["inspected_by"] = actor_id
    cr["inspected_at"] = now()
    save_waypoint_state(wp)
    append_audit(actor_id, actor.get("team_space", "default"), "inspect_diff", f"waypoint:{cr_id}", "ALLOW", "Diff inspected prior to approval")
    emit("waypoint", f"{actor['name']} inspected diff for {cr_id} ({cr['req_id']})")
    return cr


def decide_change_request(actor_id: str, cr_id: str, action: str, comment: str = "") -> dict[str, Any]:
    """Step 2 of Two-Step Human Governance: Approve & Commit to WayPoint (or Reject with reason)."""
    enforce_human_approver(actor_id, "WayPoint CR sign-off", ["role_systems_ai", "role_system2", "role_ceo", "role_cto", "role_coo", "u_rahul"])
    wp = load_waypoint_state()
    cr = next((c for c in wp["change_requests"] if c["cr_id"] == cr_id), None)
    if not cr or cr["status"] not in ("Pre-Staged", "Pending"):
        raise ValueError(f"{cr_id} is not waiting for approval")
    if action == "approve" and not cr.get("inspected_by"):
        raise ValueError("Two-step governance: Inspect Diff before approving this Change Request.")
    if action == "reject" and not comment.strip():
        raise ValueError("Rejection requires an explanatory comment.")

    actor = user(actor_id)
    if action == "reject":
        cr["status"] = "Rejected"
        cr["comment"] = comment
        save_waypoint_state(wp)
        emit("waypoint", f"{cr_id} REJECTED by {actor['name']}: {comment}")
        ms_graph.send_teams_card(
            team_space="space_cad_mech",
            title=f"WayPoint {cr_id} Rejected",
            summary=f"Rejected by {actor['name']}: {comment}",
            action_ref={"type": "waypoint_cr", "id": cr_id},
            target_role="role_3d_cad",
        )
        return cr

    if action != "approve":
        raise ValueError("action must be approve or reject")

    cr["status"] = "Committed"
    cr["approved_by"] = actor_id
    cr["committed_at"] = now()
    cr["comment"] = comment or "Approved via two-step Inspect Diff -> Approve"

    # Update live requirement / milestone / tracked parameters in WayPoint
    for req in wp.get("requirements", []):
        if req["req_id"] == cr["req_id"]:
            proposed = cr["diff"].get("proposed_values", {})
            if "mass_g" in proposed:
                req["max_mass_g"] = max(req["max_mass_g"], float(proposed["mass_g"]))
                req["baseline_mass_g"] = float(proposed["mass_g"])
                update_tracked_parameter("PRM-HSG-MASS", float(proposed["mass_g"]), "Committed", f"WayPoint {cr['cr_id']}")
            if "thermal_margin_c" in proposed:
                req["current_thermal_margin_c"] = float(proposed["thermal_margin_c"])
                update_tracked_parameter("PRM-HSG-THM", float(proposed["thermal_margin_c"]), "Committed", f"WayPoint {cr['cr_id']}")
            req["revision"] = chr(ord(req["revision"]) + 1)
    for m in wp.get("milestones", []):
        if cr["req_id"] in m.get("linked_reqs", []):
            m["status"] = "Baseline Updated (Committed)"

    save_waypoint_state(wp)
    emit("waypoint", f"{cr_id} COMMITTED to WayPoint ({cr['req_id']}) by {actor['name']}")
    from backend.connectors import gitlab_client, teams_client
    teams_client.post_channel_card(
        team_space="space_executive",
        title=f"Design Freeze Update: {cr_id} Committed",
        summary=f"{cr['req_id']} updated after {actor['name']} signed off on {cr['artifact']}.",
        target_id=cr_id,
        action_type="waypoint_cr",
    )
    gitlab_client.create_sync_issue(
        cr_id,
        f"WayPoint {cr_id} committed ({cr['req_id']}): sync config/housing_limits.yaml",
        f"Committed by {actor['name']}. Diff: {cr['diff'].get('delta_summary', '')}",
    )

    # Memorable result.ok Joiner: distill verified human-approved workflow into shared graph
    record_verified_trace(
        role_space=actor.get("team_space", "space_systems_ai"),
        intent=f"Approve and commit WayPoint CR for {cr['req_id']} from {cr['artifact']}",
        preconditions=["cr_staged_awaiting_human", "diff_inspected", "human_signoff"],
        steps=[
            {"tool": "waypoint.inspect_diff", "op": f"Inspect diff for {cr['req_id']}"},
            {"tool": "waypoint.commit_cr", "op": f"Commit {cr['cr_id']} to locked baseline"},
            {"tool": "gitlab.open_downstream_issue", "op": "Create CODEOWNERS sync issue"},
        ],
        postconditions=["baseline_committed", "graph_compounded"],
        schema_hash="sha_commit_v1",
        result_ok=True,
        zero_llm_replay=True,
        tokens_used=0,
        tool_calls=3,
        latency_ms=14.5,
        access_group=cr.get("access_group", "general"),
        keywords=[cr["cr_id"].lower(), cr["req_id"].lower(), "commit", "approve", "diff"],
    )
    return cr
