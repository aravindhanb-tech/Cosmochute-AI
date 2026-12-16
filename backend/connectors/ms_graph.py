import uuid
from typing import Any

from backend.core.store import approvers_for, emit, load, now, primary_role_id, save


def local_document_preview(file_rel: str, doc_id: str, access_group: str, actor_groups: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """Preview metadata for a document held in the local register (live SharePoint files use m365_client.inspect)."""
    if access_group not in actor_groups:
        return {
            "allowed": False,
            "reason": f"Policy Gate blocked preview of {doc_id} (requires '{access_group}').",
            "fallback_owner": "CEO / Leadership or Systems / AI Engineer",
        }
    return {
        "allowed": True,
        "mode": "pdf_native" if file_rel.lower().endswith(".pdf") else "parsed_excerpt",
        "doc_id": doc_id,
        "file_url": f"/file/{file_rel}",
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
        target_role=(approvers_for("Final sign-off") or [primary_role_id()])[0],
        access_group="exec_strategy",
    )


def post_teams_message(user_id: str, summary: str, title: str | None = None, channel: str | None = None) -> dict[str, Any]:
    """Post an in-app note to the user's Team Space feed (not sent to Microsoft Teams in this read-only phase)."""
    import re
    from backend.core.auth import handle_for
    from backend.core.store import append_audit, user
    actor = user(user_id)
    text = summary.strip()
    if not text:
        raise ValueError("Message cannot be empty")
    h = handle_for(actor.get("email", ""), user_id)
    mentions = list(dict.fromkeys(re.findall(r"@[a-z0-9_]+", text.lower())))
    ch_name = (channel or "").strip() or f"#{actor.get('team_space', 'general')}"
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
