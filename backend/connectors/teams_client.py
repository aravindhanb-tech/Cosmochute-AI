"""Live Microsoft Teams Adaptive Card Publisher & Verified Action Callback Handler."""
from typing import Any

from backend.connectors import ms_graph, waypoint_client, workflow
from backend.connectors.common import http_json, idempotency_key
from backend.connectors.sharepoint_client import get_app_access_token
from backend.core import auth_policy
from backend.core.config import get_config
from backend.core.store import append_audit, claim_event_idempotency, emit, record_event_idempotency_result, user


def build_adaptive_card(
    title: str,
    summary: str,
    target_id: str,
    action_type: str = "waypoint_cr",
) -> dict[str, Any]:
    """Build standard Microsoft Teams Adaptive Card JSON with 1-click Inspect/Approve/Dismiss actions."""
    return {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.5",
        "body": [
            {"type": "TextBlock", "size": "Medium", "weight": "Bolder", "text": title},
            {"type": "TextBlock", "wrap": True, "text": summary},
        ],
        "actions": [
            {"type": "Action.Submit", "title": "Inspect Diff", "data": {"verb": "inspect", "type": action_type, "id": target_id}},
            {"type": "Action.Submit", "title": "Approve & Commit", "style": "positive", "data": {"verb": "approve", "type": action_type, "id": target_id}},
            {"type": "Action.Submit", "title": "Dismiss", "style": "destructive", "data": {"verb": "reject", "type": action_type, "id": target_id}},
        ],
    }


def post_channel_card(
    team_space: str,
    title: str,
    summary: str,
    target_id: str = "CR-302",
    action_type: str = "waypoint_cr",
    access_group: str = "general",
    is_private_dm: bool = False,
) -> dict[str, Any]:
    """Post an Adaptive Card to a Teams channel (strictly enforcing private DM isolation)."""
    if is_private_dm:
        # Never ingest or broadcast private 1:1 DMs into shared Team Space memory
        return {"ok": True, "isolated_private_dm": True}

    local_card = ms_graph.send_teams_card(
        team_space=team_space,
        title=title,
        summary=summary,
        action_ref={"type": action_type, "id": target_id},
        access_group=access_group,
    )
    cfg = get_config()
    card_payload = build_adaptive_card(title, summary, target_id, action_type)
    if cfg.teams_live_configured:
        token = get_app_access_token()
        url = f"https://graph.microsoft.com/v1.0/teams/{cfg.teams_team_id}/channels/{cfg.teams_channel_id}/messages"
        _, res = http_json(
            "POST",
            url,
            headers={"Authorization": f"Bearer {token}"},
            body={
                "body": {"contentType": "html", "content": f"<b>{title}</b><br/>{summary}<attachment id='card1'></attachment>"},
                "attachments": [{"id": "card1", "contentType": "application/vnd.microsoft.card.adaptive", "content": card_payload}],
            },
        )
        return {"ok": True, "mode": "microsoft_graph", "local_card": local_card, "graph_response": res}

    return {"ok": True, "mode": "local_seeded", "local_card": local_card, "adaptive_card": card_payload}


def handle_action_callback(headers: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Handle 1-click Teams Adaptive Card callbacks after verifying caller identity via auth_policy."""
    if payload.get("chatType") == "oneOnOne":
        raise PermissionError("Private 1:1 DMs are isolated from shared team governance callbacks")

    actor_id = auth_policy.resolve_actor_from_request(headers, explicit_actor=payload.get("user"))
    actor = user(actor_id)
    verb = str(payload.get("verb", "inspect")).lower()
    action_type = str(payload.get("type", "waypoint_cr"))
    target_id = str(payload.get("id", ""))
    comment = str(payload.get("comment", "Approved via Microsoft Teams card"))

    ev_hash = idempotency_key("teams_action", actor_id, verb, action_type, target_id)
    is_new, prior = claim_event_idempotency(ev_hash, "teams", f"{action_type}:{verb}")
    if not is_new:
        return {"ok": True, "deduplicated": True, "prior": prior}

    if action_type == "waypoint_cr":
        if verb == "inspect":
            from backend.connectors import waypoint
            res = waypoint.inspect_change_request(actor_id, target_id)
        elif verb == "approve":
            res = waypoint_client.commit_cr(target_id, actor_id, comment)
        else:
            from backend.connectors import waypoint
            res = waypoint.decide_change_request(actor_id, target_id, "reject", comment)
    elif action_type == "doc_approval":
        if verb == "inspect":
            res = workflow.inspect_approval_diff(actor_id, target_id)
        else:
            res = workflow.decide(actor_id, target_id, "approve" if verb == "approve" else "reject", comment)
    else:
        raise ValueError(f"Unsupported Teams card action type: {action_type}")

    append_audit(actor_id, actor.get("team_space", "default"), f"teams_card_{verb}", target_id, "ALLOW", f"Teams callback executed by {actor['role']}")
    emit("teams", f"Teams card '{verb}' executed on {target_id} by {actor['role']}")
    record_event_idempotency_result(ev_hash, {"target_id": target_id, "verb": verb})
    return {"ok": True, "deduplicated": False, "result": res}
