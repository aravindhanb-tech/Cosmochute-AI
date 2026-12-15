"""Microsoft Graph Connector: Teams Adaptive Cards, Scoped Team Spaces & SharePoint Sync."""
import uuid
from typing import Any

from backend.core.config import get_config
from backend.core.store import emit, load, now, save


def get_sharepoint_embed_preview(file_rel: str, doc_id: str, access_group: str, actor_groups: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """Return Graph embed preview metadata (POST /drives/{drive-id}/items/{item-id}/preview) after RBAC check."""
    if access_group not in actor_groups:
        return {
            "allowed": False,
            "reason": f"Microsoft Graph / Policy Gate blocked preview of {doc_id} (requires '{access_group}').",
            "fallback_owner": "CEO / Leadership or Systems / AI Engineer",
        }
    cfg = get_config()
    is_pdf = file_rel.lower().endswith(".pdf")
    return {
        "allowed": True,
        "mode": "graph_iframe" if cfg.ms_graph_tenant_id else ("pdf_native" if is_pdf else "parsed_excerpt"),
        "doc_id": doc_id,
        "file_url": f"/file/{file_rel}",
        "graph_preview_endpoint": f"/drives/kestrel-kr1/items/{doc_id}/preview",
        "sharepoint_web_url": f"https://cosmochute.sharepoint.com/sites/KestrelKR1/{file_rel}",
    }


def send_teams_card(
    team_space: str,
    title: str,
    summary: str,
    action_ref: dict[str, Any] | None = None,
    target_role: str = "all",
    access_group: str = "general",
) -> dict[str, Any]:
    """Emit a Microsoft Teams Adaptive Card scoped strictly to a Team Space & access group."""
    cards = load("teams_cards", [])
    card = {
        "card_id": f"CARD-{uuid.uuid4().hex[:6].upper()}",
        "team_space": team_space,
        "target_role": target_role,
        "access_group": access_group,
        "title": title,
        "summary": summary,
        "action_ref": action_ref or {},
        "created_at": now(),
        "status": "Active",
    }
    cards.insert(0, card)
    save("teams_cards", cards[:40])
    emit("teams", f"[{team_space}] {title}: {summary}", team_space=team_space)
    return card


def _seed_teams_cards() -> list[dict[str, Any]]:
    return []  # demo data removed; live Teams data comes from ms_oauth (Microsoft Graph)





def _seed_teams_messages() -> list[dict[str, Any]]:
    return []  # demo data removed; live Teams data comes from ms_oauth (Microsoft Graph)





def list_teams_cards(groups: tuple[str, ...] | list[str], team_space: str | None = None) -> list[dict[str, Any]]:
    """Return Teams cards permitted for the signed-in user's Entra groups & Team Space."""
    cards = load("teams_cards", [])
    if not cards:
        cards = _seed_teams_cards()
        save("teams_cards", cards)
    out = []
    for c in cards:
        if c.get("access_group", "general") not in groups:
            continue
        if team_space == "space_intern_scoped" and c["team_space"] not in ("space_intern_scoped", "all"):
            continue
        out.append(c)
    return out


def list_teams_messages(groups: tuple[str, ...] | list[str], team_space: str | None = None) -> list[dict[str, Any]]:
    """Return live Teams channel conversations permitted for the user's Entra groups."""
    msgs = load("teams_messages", [])
    if not msgs:
        msgs = _seed_teams_messages()
        save("teams_messages", msgs)
    out = []
    for m in msgs:
        if m.get("access_group", "general") not in groups:
            continue
        if team_space == "space_intern_scoped" and m.get("access_group") != "general":
            continue
        out.append(m)
    return out


def publish_exec_brief(title: str, summary: str, blockers: list[str]) -> dict[str, Any]:
    """Deliver a concise CEO / Leadership executive brief without low-level CAD or code noise."""
    body = summary + (" | Blockers: " + "; ".join(blockers) if blockers else "")
    return send_teams_card(
        team_space="space_executive",
        title=title,
        summary=body,
        action_ref={"type": "exec_brief"},
        target_role="role_ceo",
        access_group="exec_strategy",
    )


def post_teams_message(user_id: str, summary: str, title: str | None = None, channel: str | None = None) -> dict[str, Any]:
    """Allow a signed-in user to post a manual message into their scoped Microsoft Teams channel."""
    import re
    from backend.core.auth import handle_for
    from backend.core.store import append_audit, user
    actor = user(user_id)
    text = summary.strip()
    if not text:
        raise ValueError("Message cannot be empty")
    h = handle_for(actor.get("email", ""), user_id)
    mentions = list(dict.fromkeys(re.findall(r"@[a-z0-9_]+", text.lower())))
    ch_name = (channel or "").strip() or (
        "#kr1-avionics-systems" if "systems" in actor.get("groups", []) else "#kr1-mechanical"
    )
    msg_entry = {
        "msg_id": f"MSG-{uuid.uuid4().hex[:6].upper()}",
        "channel": ch_name,
        "team_space": actor.get("team_space", "general"),
        "access_group": "general",
        "sender_id": user_id,
        "sender_name": actor.get("name", actor["role"]),
        "sender_email": actor.get("email", user_id),
        "sender_handle": h,
        "text": text,
        "reply_by_ai": "",
        "mentions": mentions,
        "timestamp": now(),
    }
    msgs = load("teams_messages", []) or _seed_teams_messages()
    msgs.insert(0, msg_entry)
    save("teams_messages", msgs[:80])
    append_audit(user_id, actor.get("team_space", "general"), "teams_message_post", f"teams:{ch_name}", "ALLOW", f"{h} posted in {ch_name}: {text[:80]}")
    return send_teams_card(
        team_space=actor.get("team_space", "general"),
        title=title or f"{h} · {ch_name}",
        summary=text,
        action_ref={"type": "manual_post", "by": user_id, "handle": h, "mentions": mentions, "channel": ch_name},
        target_role=user_id,
        access_group="general",
    )
